#!/usr/bin/env python3
"""Turns the machine code of one game function into structured C++: what the generators for whole families of classes build on.

    translate.py ADDRESS...        prints the statements (without knowledge of the class: for trying out)

A function is executed symbolically, block by block. Registers hold expressions; what has an effect (calls, stores) becomes a
statement, in the game's order; a value read from memory is kept in a variable when something could change that memory before
the value is used. Branches become if/else up to where the ways meet again, and loops become loops. Afterwards the common
idioms of the compiler are recognised (reading and setting a block state's property, making and freeing a text, releasing a
shared pointer). What the translator does not know it refuses (Unsupported) instead of guessing."""
import results
import collections, copy, itertools, os, re, struct, sys
from extents import separate_objects, stepped_into

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from machine import IMPORTS, Machine, CONDITIONS, VOLATILE, save_helper

MASK = 0xFFFFFFFF
IMAGE = None


BYTES = {'u8': 1, 'u16': 2, 's16': 2, 'u32': 4, 's32': 4, 'f32': 4, 'u64': 8, 'f64': 8}
NUMBER_REGISTERS = {f'f{n}' for n in range(1, 14)}            # what floating point arguments come in

class Unsupported(Exception): pass


def signed(n, bits=32): return n - (1 << bits) if n >> (bits - 1) & 1 else n
def C(n): return ('c', n & MASK)
def is_c(e, n=None): return e[0] == 'c' and (n is None or e[1] == n & MASK)


class Call:
    """a call, both as a statement and as the value it gives"""
    def __init__(self, kind, target, args, slot=None, owner=None, result='r3'):
        self.kind, self.target, self.args, self.slot, self.owner = kind, target, args, slot, owner
        self.result, self.name, self.inline, self.loop, self.boolean = result, None, False, None, False
        self.wide = False            # is its result a number of 64 bits?
        self.site, self.numeric = None, False          # where it is in the machine code; is its result used as a number (and not only looked at for zero)?
        self.first = False           # the object is the second argument, the place for the result the first


class Var:
    truth = False                      # kept so that its calls happen in time: never anything but true or false
    around = None                      # the conversion its value is in the middle of
    def __init__(self, init=None, floating=False, loop=None, why=''):
        self.wide = init is not None and wide(init)
        self.init, self.floating, self.name, self.loop, self.why = init, floating, None, loop, why


class Let:                           # a variable gets its first value (or none yet)
    def __init__(self, var, value): self.var, self.value = var, value
class Assign:
    def __init__(self, var, value): self.var, self.value = var, value
class Eval:
    def __init__(self, call): self.call = call
class Store:
    def __init__(self, size, address, value): self.size, self.address, self.value = size, address, value
class If:
    def __init__(self, condition, then, other): self.condition, self.then, self.other = condition, then, other
class Loop:
    def __init__(self, body, loop): self.body, self.loop = body, loop
class Return:
    def __init__(self, value): self.value = value
class Break: pass
class Continue: pass
class Goto:
    """leaves several loops at once: to the end of `loop`, or (next) to its next turn"""
    def __init__(self, loop, next=False): self.loop, self.next = loop, next


def children(e):
    """the expressions inside an expression"""
    k = e[0]
    if k in ('c', 'arg', 'sp', 'var', 'fc', 'c64'): return ()
    if k == 'call': return ()
    return tuple(x for x in e[1:] if isinstance(x, tuple))


def rebuild(e, f):
    return tuple(f(x) if isinstance(x, tuple) else x for x in e) if children(e) else e


def walk(e):
    yield e
    for x in children(e): yield from walk(x)


def add(a, b):
    if a[0] == 'c': a, b = b, a
    if b[0] == 'c':
        if b[1] == 0: return a
        if a[0] == 'c': return C(a[1] + b[1])
        if a[0] == 'sp': return ('sp', a[1] + signed(b[1]))
        if a[0] == 'add' and a[2][0] == 'c': return add(a[1], C(a[2][1] + b[1]))
    return ('add', a, b)


BOOLEAN = {'cmp', 'and2', 'or2', 'not1'}
def boolean(e): return e[0] in BOOLEAN or e[0] == 'var' and e[1].truth or is_c(e, 0) or is_c(e, 1) or e[0] == 'call' and e[1].boolean or e[0] == 'sel' and boolean(e[2]) and boolean(e[3])
def truth(e): return boolean(e) and e[0] != 'c'
WIDE_RESULTS = {0x82458F10, 0x82400300}              # Mth::getSeed, Level::getGameTime


WIDE_ARGUMENTS = set()                               # the registers of the arguments of 64 bits, in the function that is being translated


def wide(e):
    """does a value have 64 bits?"""
    k = e[0]
    if k == 'ld': return e[1] == 'u64'
    if k == 'var': return e[1].wide
    if k == 'arg': return e[1] in WIDE_ARGUMENTS
    if k == 'sel': return wide(e[2]) or wide(e[3])
    if k == 'call': return e[1].wide or e[1].kind == 'direct' and e[1].target in WIDE_RESULTS
    return k in ('seeds', 'pair', 'shl64', 'sum64', 'sub64', 'op64', 'c64', 'd2l', 'bits64')


MEMORY_COPY = 0x82B8E8B0
STORED = {'stb': 1, 'sth': 2, 'stw': 4, 'stfs': 4, 'std': 8, 'stfd': 8}          # how many bytes an instruction stores
SETUP_ANIM, POSE_SIZE = 2, 80         # the place of Model::setupAnim in its table; the structure of parameters it is given by value
SHORT = {'cmpwi', 'cmplwi', 'cmpw', 'cmplw', 'rlwinm', 'rlwimi', 'clrlwi', 'rotlwi', 'slw', 'srw', 'sraw', 'srawi', 'mullw', 'mulhw', 'mulhwu', 'divw', 'divwu', 'extsw', 'extsh', 'extsb', 'cntlzw'}          # these look at the lower half of a register only
def long(e): return wide(e) or e[0] in ('s64', 'u64')
def c64(n): return ('c64', n & (1 << 64) - 1)
def whole(e):
    """a constant of 64 bits as a signed number, or None"""
    if e[0] == 'c64': return signed(e[1], 64)
    if e[0] == 'c': return signed(e[1])
    if e[0] == 'pair' and e[1][0] == e[2][0] == 'c': return signed(e[1][1] << 32 | e[2][1], 64)
    return None
RANDOM = ('pair', ('c', 5), ('c', 0xDEECE66D))              # java.util.Random's multiplier


def narrow(e, bits):
    """the low bits of a number"""
    if e[0] == 'lowbit': return e[1] if bits == 1 else narrow(e[1], bits)
    if e[0] == 'c': return C(e[1] & ((1 << bits) - 1))
    if bits >= 8 and (boolean(e) or e[0] == 'ld' and e[1] == 'u8'): return e
    if bits >= 16 and e[0] == 'ld' and e[1] == 'u16': return e
    if e[0] in ('u8', 'u16') and int(e[0][1:]) <= bits: return e
    return (f'u{bits}', e) if bits in (8, 16) else ('and', e, C((1 << bits) - 1))


def negate(c):
    k = c[0]
    if k == 'not1': return c[1]
    if k == 'cmp' and c[2] != 'f': return ('cmp', {'==': '!=', '!=': '==', '<': '>=', '>=': '<', '>': '<=', '<=': '>'}[c[1]], *c[2:])
    if k == 'cmp' and c[1] in ('==', '!='): return ('cmp', '!=' if c[1] == '==' else '==', *c[2:])
    if k == 'and2': return ('or2', negate(c[1]), negate(c[2]))
    if k == 'or2': return ('and2', negate(c[1]), negate(c[2]))
    return ('not1', c)


LONG_ANSWERS = []


def compare(op, kind, a, b):
    if kind != 'f' and a[0] == 'c' and b[0] == 'c':
        x, y = (signed(a[1]), signed(b[1])) if kind == 's' else (a[1], b[1])
        return C(int({'==': x == y, '!=': x != y, '<': x < y, '>=': x >= y, '>': x > y, '<=': x <= y}[op]))
    if is_c(b, 0) and op in ('==', '!='):
        inner = a[1] if a[0] == 'u8' and a[1][0] == 'call' else a
        if a[0] == 'u8' and inner[0] == 'call' and inner[1].wide: LONG_ANSWERS.append(inner[1]); return ('cmp', op, kind, a, b)          # all 64 bits are kept, but only the lowest byte is the answer
        if a[0] == 'u8' and inner[0] == 'call' and not inner[1].numeric: inner[1].boolean = True; return inner if op == '!=' else ('not1', inner)
        if boolean(a) and a[0] != 'c': return a if op == '!=' else negate(a)
    return ('cmp', op, kind, a, b)


def select(c, a, b):
    if a == b: return a
    if c[0] == 'c': return a if c[1] else b
    if is_c(a, 1) and is_c(b, 0): return c
    if is_c(a, 0) and is_c(b, 1): return negate(c)
    if is_c(b, 0) and truth(a): return ('and2', c, a)
    if is_c(a, 0) and truth(b): return ('and2', negate(c), b)
    if is_c(a, 1) and truth(b): return ('or2', c, b)
    if is_c(b, 1) and truth(a): return ('or2', negate(c), a)
    return ('sel', c, a, b)


class State:
    def __init__(self, regs=None, stack=None, given=()): self.regs, self.stack, self.given = regs or {}, stack or {}, set(given)          # given: registers set since the last call
    def copy(self): return State(dict(self.regs), dict(self.stack), self.given)


class Types:
    """What the translator asks about classes; a family of classes brings its own."""
    def object(self, expression): return None                     # the class of the object at an address
    def virtual(self, owner, slot, written): return None           # registers a virtual method takes, or None; `written` are those that seem to be given
    def implementations(self, owner, slot): return []
    def arity(self, owner, slot): return 0                          # how many arguments a virtual method takes, when they are more than fit in registers
    def doubt(self, function, expression): return False          # an object did not take what a caller gave it: is its class only a guess?
    def long(self, call): return False                         # does it give a number of 64 bits?
    def certain(self, call): return False                      # does it give true or false and nothing else?
    def kinds(self): return {}                                     # address of a value type -> property kind
    boxed = {}                                                      # address of a boxed value's table -> property kind


ASSIGN, WCSLEN, DELETE, RELEASE = 0x82228648, 0x82B8EEA0, 0x82B8E638, 0x82223410
THROWS = {0x82AE5FA0, 0x82AE5F50}          # these do not come back (std::out_of_range, std::length_error)
BOX, UNBOX, TIDY = 0x82848050, 0x82848068, 0x82226D38
GET_VALUE, SET_VALUE, IS_TYPE = 42, 43, 1


def text_at(address):
    """the text (of narrow or wide characters) at an address"""
    global IMAGE
    if IMAGE is None:
        from decomp import WORK
        IMAGE = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
    at, text = address - 0x82000000, ''
    step = 2 if IMAGE[at] == 0 and IMAGE[at + 1] else 1
    while len(text) < 4000:
        c = IMAGE[at] if step == 1 else IMAGE[at] << 8 | IMAGE[at + 1]
        if c == 0: break
        text += chr(c); at += step
    return text


SCANNING = {0x82B923D0, 0x82B92370}          # swscanf_s, sscanf_s: they read values out of a text


def format_count(address, function=None):
    """how many values a format string asks for; the scanning functions also want the size of every place for a text, and nothing for a value that is skipped (`*`)"""
    if function in SCANNING:
        return sum(2 if m[2] in 'sScC[' else 1 for m in re.finditer(r'%(\*?)[0-9]*(?:hh|h|ll|l|L|w|I64|I32|I|z)?([a-zA-Z%[])', text_at(address)) if m[2] != '%' and not m[1])
    return sum(1 + m[1].count('*') for m in re.finditer(r'%([-+ #0-9.*]*)(?:hh|h|ll|l|L|w|I64|I32|I|z)?([a-zA-Z%])', text_at(address)) if m[2] != '%')


class Forgotten(Exception):
    """an argument was set for a call, but what the register holds was let go of on the way: once more from the start, keeping it"""
    def __init__(self, register): self.register = register


class LongResult(Exception):
    """the result of a call turns out to be a number of 64 bits: once more from the start, knowing that"""
    def __init__(self, site): self.site = site


def floating_results(statements, floating):
    """a call leaves something in r3 and f1; where its result goes to a floating point variable or place, f1 is meant"""
    def all_of(body):
        for s in body:
            yield s
            for b in ([s.then, s.other] if isinstance(s, If) else [s.body] if isinstance(s, Loop) else []): yield from all_of(b)
    def is_number(e): return is_number(e[2]) or is_number(e[3]) if e[0] == 'sel' else floating(e)
    changed = True
    def mark(e):
        nonlocal changed
        if e[0] == 'call' and e[1].result != 'f1': e[1].result = 'f1'; changed = True
        elif e[0] == 'sel': mark(e[2]); mark(e[3])
        elif e[0] == 'var' and not e[1].floating: e[1].floating = changed = True
    while changed:
        changed = False
        for s in all_of(statements):
            if isinstance(s, (Let, Assign)) and s.value is not None and (s.var.floating or is_number(s.value)):
                if not s.var.floating: s.var.floating = changed = True
                mark(s.value)
            elif isinstance(s, Store) and s.size[0] == 'f': mark(s.value)


def numeric_uses(statements):
    """where the calls are whose result was taken for true or false, although some of the code uses it as a number"""
    found, kept = set(), {}
    def all_of(body):
        for s in body:
            yield s
            for b in ([s.then, s.other] if isinstance(s, If) else [s.body] if isinstance(s, Loop) else []): yield from all_of(b)
    def look(e, truth):
        while e[0] == 'u8' and truth: e = e[1]
        k = e[0]
        if k == 'call':
            if not truth and e[1].boolean and e[1].site is not None: found.add(e[1].site)
        elif k in ('not1', 'and2', 'or2'):
            for x in e[1:]: look(x, True)
        elif k == 'sel': look(e[1], True); look(e[2], truth); look(e[3], truth)
        elif k == 'cmp' and is_c(e[4], 0) and e[1] in ('==', '!='): look(e[3], True)
        else:
            for x in children(e): look(x, False)
    every = list(all_of(statements))
    returned = [s.value for s in every if isinstance(s, Return) and s.value is not None]
    answers = all(boolean(v[1] if v[0] == 'u8' else v) for v in returned)
    truths = set()                                              # variables that hold a result and are only looked at for zero
    for s in every:
        if isinstance(s, If): look(s.condition, True)
        elif isinstance(s, Return) and s.value is not None: look(s.value, answers)
        elif isinstance(s, Store): look(s.address, False); look(s.value, False)
        elif isinstance(s, Eval):
            for a in s.call.args: look(a, False)
        elif isinstance(s, (Let, Assign)) and s.value is not None: look(s.value, False)
    return found


def start_of(kept): return [Let(v, None) for _, v in sorted(kept.items())]


class Translator:
    def __init__(self, machine, types=None):
        self.machine, self.types = machine, types or Types()

    def translate(self, address, returns=None, start={}, wide_arguments=()):
        """the function's statements; `wide_arguments` are the registers of its arguments of 64 bits"""
        outside = set(WIDE_ARGUMENTS)                            # a function is looked at while another one is translated
        WIDE_ARGUMENTS.clear(); WIDE_ARGUMENTS.update(wide_arguments)
        try: return self.translate_all(address, returns, start)
        finally: WIDE_ARGUMENTS.clear(); WIDE_ARGUMENTS.update(outside)

    def translate_all(self, address, returns, start):
        self.numbers = set()                                     # the calls whose result is a number, though it is also held against zero
        self.long_results = set()                                # the calls that give a number of 64 bits
        self.cut, self.unset, self.patience, self.wanted = None, {}, 1, set()
        while True:
            try: out = self.translate_once(address, returns, start)
            except LongResult as e: self.long_results.add(e.site); continue
            except Forgotten as e: self.wanted.add(e.register); continue
            except Unsupported as e:          # ways that only seem to go on after something was thrown
                unset = re.match(r'reads a place of the frame \((\d+)\) that was not written as (\w+)', str(e))
                if unset and int(unset[1]) not in self.unset: self.unset[int(unset[1])] = unset[2]          # read before it is written, or on a way that is never taken
                elif 'for a format that was not found' in str(e) and (r := re.search(r'\((r\d+)\)', str(e))[1]) not in self.wanted: self.wanted.add(r)
                elif 'too much code' in str(e) and self.patience == 1: self.patience = 6
                elif not self.cut and re.search('two ways in|holds nothing known', str(e)):
                    f = self.cut = copy.deepcopy(self.machine.function(address))
                    for b in f.blocks.values():
                        if any(i.op == 'bl' and (i.target in self.machine.last or i.target in THROWS) for i in b.code): b.next = []
                    self.settled_test(f.blocks[f.address])
                else: raise
                continue
            floating_results(out, self.floating)
            more = numeric_uses(out) - self.numbers
            if not more: return out
            self.numbers |= more

    def translate_once(self, address, returns, start):
        """[statements]; `returns` is None, 'r3' or 'f1', `start` what registers hold that is not simply an argument"""
        self.f = f = self.machine.function(address)
        if self.cut: f = self.f = self.cut
        self.returns = returns
        self.live = self.machine.liveness(f, returns={returns} if returns else set())[2]
        if self.wanted: self.live = {l: set(s) | self.wanted - {'r3', 'f1'} for l, s in self.live.items()}
        self.escaped = sorted({self.offset(i) for b in f.blocks.values() for i in b.code if i.op == 'addi' and i.args[1] == 'r1' and i.args[0] != 'r1' and int(i.args[2]) >= 0})
        self.escaped = separate_objects(self.escaped, self.machine, address)
        self.reached, self.indexed = set(), set()
        self.sizes = {}
        if self.raw: self.escaped = [min([0] + [i.memory(i.args[-1])[0] for b in f.blocks.values() for i in b.code if i.op in (self.LOADS.keys() | self.STORE.keys()) and i.args[-1].endswith('(r1)') and i.op != 'stwu'] + [int(i.args[2]) for b in f.blocks.values() for i in b.code if i.op == 'addi' and i.args[1] == 'r1' and i.args[0] not in ('r1', 'r12')]) - 8 & -8]
        self.steps = {} if self.raw else {o: o + step for o, step in stepped_into(self.machine.lines.get(address, ())).items()}          # where a loop starts, one element before an object: the object
        self.takes, self.smallness = self.machine.takes[address], {}
        self.predecessors = collections.Counter(n for b in f.blocks.values() for n in b.next)
        self.find_loops()
        self.loops, self.budget = [], (120 + 16 * len(f.order)) * self.patience
        state = State({r: ('arg', r) for r in [f'r{n}' for n in range(3, 11)] + [f'f{n}' for n in range(1, 14)]})
        if address in self.poses():                              # the places of r4 to r9 are taken by the six numbers
            for n in range(4, 10): del state.regs[f'r{n}']
        for n in range(14, 32): state.regs[f'r{n}'], state.regs[f'f{n}'] = ('arg', f'r{n}'), ('arg', f'f{n}')
        state.regs['r1'], state.regs['r13'] = ('sp', f.frame), ('arg', 'r13')
        state.regs.update(start)
        for o, size in self.unset.items(): state.stack[o] = (size, ('fc', 0.0, size) if size[0] == 'f' else ('c64', 0) if size == 'u64' else C(0))
        self.unread, self.fresh, self.site, self.outgoing = {}, True, None, set()
        # an argument on the stack that the function changes where it stands
        for i in [i for b in f.blocks.values() for i in b.code if i.op in self.STORE and i.args[-1].endswith('(r1)')]:
            o, size = i.memory(i.args[-1])[0], self.STORE[i.op]
            if not self.raw and o >= f.frame + 0x50 and o not in state.stack: state.stack[o] = (size, self.load(state, size, ('sp', o), []))
        given = [Store('u64', ('sp', f.frame + 0x10 + 8 * n), ('arg', f's{n}')) for n in range(8, self.stack_count(address))] if self.raw else []
        if self.flat: return given + self.in_steps(state)
        out, end = self.run(address, None, state)
        out[:0] = given
        if end is not None: raise Unsupported('falls off the end')
        while out and isinstance(out[-1], Return) and out[-1].value is None: out.pop()
        return out

    cut, unset, patience, wanted, pose = None, {}, 1, set(), None
    flat = False                     # the blocks are written as numbered steps, for functions whose jumps make no loops and ways that meet
    raw = False                      # the frame is kept as memory, for functions that put things there in ways that cannot be followed

    def settled_test(self, first):
        """a test at the end of the first block between two numbers that are known is no test"""
        known, test = {}, None
        for i in first.code:
            if i.op == 'li': known[i.args[0]] = int(i.args[1]); continue
            if i.op == 'mr' and i.args[1] in known: known[i.args[0]] = known[i.args[1]]; continue
            if i.op == 'cmpwi' and i.args[-2] in known: test = known[i.args[-2]], int(i.args[-1])
            for r in i.writes: known.pop(r, None)
        way = {'bge': lambda x, y: x >= y, 'ble': lambda x, y: x <= y, 'bgt': lambda x, y: x > y, 'blt': lambda x, y: x < y}.get(first.code[-1].op)
        if test and way and len(first.next) == 2: first.next = [first.next[0] if way(*test) else first.next[1]]; first.code.pop()

    def offset(self, i): return int(i.args[2])

    # ---- the shape of the code
    def find_loops(self):
        f, order = self.f, self.f.order
        every = set(order)
        dominators = {l: set(every) for l in order}; dominators[f.address] = {f.address}
        before = collections.defaultdict(set)
        for l in order:
            for n in f.blocks[l].next: before[n].add(l)
        reachable, todo = set(), [f.address]
        while todo:
            l = todo.pop()
            if l in reachable or l not in f.blocks: continue
            reachable.add(l); todo += [n for n in f.blocks[l].next if n in f.blocks]
        changed = True
        while changed:
            changed = False
            for l in order:
                if l == f.address or l not in reachable: continue
                sets = [dominators[p] for p in before[l] if p in reachable]
                new = set.intersection(*sets) | {l} if sets else {l}
                if new != dominators[l]: dominators[l] = new; changed = True
        self.bodies = {}
        for l in reachable:
            for n in f.blocks[l].next:
                if n in f.blocks and n in dominators[l]:
                    body, todo = {n}, [l]
                    while todo:
                        x = todo.pop()
                        if x in body: continue
                        body.add(x); todo += [p for p in before[x] if p in reachable]
                    self.bodies[n] = self.bodies.get(n, set()) | body
        # any other cycle cannot be written as a loop
        done, active = set(), set()
        def visit(l):
            stack = [(l, iter(f.blocks[l].next))]; active.add(l)
            while stack:
                at, it = stack[-1]
                for n in it:
                    if n not in f.blocks or n in done: continue
                    if n in active:
                        if n not in dominators[at] and not self.flat: raise Unsupported('a loop with two ways in')
                        continue
                    active.add(n); stack.append((n, iter(f.blocks[n].next))); break
                else: stack.pop(); active.discard(at); done.add(at); finish.append(at)
        finish = []
        visit(f.address)
        self.rank = {l: i for i, l in enumerate(reversed(finish))}

    def ends(self):
        """labels that end the code being run: the loop's start and what follows it"""
        return {x for loop in self.loops[-1:] for x in (loop['head'], loop['follow'])}

    def reach(self, label, without):
        found, todo = set(), [label]
        while todo:
            l = todo.pop()
            if l in found or l in without or l not in self.f.blocks: continue
            found.add(l); todo += self.f.blocks[l].next
        return found

    def step_to(self, label, j):
        """a value or two on the way to j: cheaper to repeat than to jump to"""
        b = self.f.blocks[label]
        return b.next == [j] and len(b.code) <= 3 and all(i.op in ('li', 'mr', 'b', 'ori', 'lis', 'addi') for i in b.code)

    def small(self, label):
        if label not in self.smallness: self.smallness[label] = self.count_small(label)
        return self.smallness[label]

    def count_small(self, label):
        """a few instructions that return: cheaper to repeat than to jump to"""
        count, calls = 0, 0
        for _ in range(4):
            b = self.f.blocks.get(label)
            if b is None: return False
            count += sum(i.op not in ('mr', 'b', 'blr', 'lwz', 'mtlr', 'addi', 'ld') for i in b.code); calls += sum(i.op in ('bl', 'bctrl') and not save_helper(i.target or 0) for i in b.code)
            if not b.next: return count <= 6 and calls <= 1
            if len(b.next) > 1: return False
            label = b.next[0]
        return False

    def join(self, a, b, stop):
        """where two ways meet again: the first place after which nothing but short returns is on both of them"""
        ends = self.ends() | ({stop} if stop is not None else set())
        if a in ends and b in ends: return a if a == b else None
        ra, rb = self.reach(a, ends), self.reach(b, ends)
        common = ra & rb
        candidates = sorted(common, key=self.rank.get)
        if stop is not None: candidates.append(stop)
        def repeats(j):
            after = {x for x in self.reach(j, ends) if not self.small(x)}
            return after & (self.reach(a, ends | {j}) | self.reach(b, ends | {j}))
        def in_order():          # first those where nothing that comes after is also reached around them
            later = []
            for j in candidates:
                if j == stop or not repeats(j): yield j
                else: later.append(j)
            yield from later
        for j in in_order():
            shared = self.reach(a, ends | {j}) & self.reach(b, ends | {j})
            if all(self.small(x) or self.step_to(x, j) for x in shared):
                if j != stop and self.small(j) and not shared - {j}:
                    later = self.reach(j, ends)
                    if len(later) <= 4 and all(self.small(x) for x in later): continue
                return j
        return None

    # ---- as numbered steps
    def in_steps(self, entry):
        """every block by itself, in a loop that goes from step to step; what a block leaves in a register for others is kept in a variable of that register"""
        order, wide_ones = [l for l in self.f.order if l in self.f.blocks], set()
        if self.f.frame and not any(i.op == 'stwu' and i.args[-1].endswith('(r1)') for i in self.f.blocks[self.f.address].code): raise Unsupported('a frame that is made on the way')
        number = {l: n for n, l in enumerate(order)}
        for _ in range(8):
            kept, step, steps, more = {}, Var(C(0)), [], set()
            number = {l: n for n, l in enumerate(order)}
            todo = list(order)
            def variable(r):
                if r not in kept:
                    v = kept[r] = Var(floating=r[0] == 'f', loop=None, why='step'); v.wide, v.truth = r in wide_ones, r == 'ca'
                return kept[r]
            def move(state, live, out):
                lets, sets = [], []
                for r in sorted(live - {'r1', 'r12', 'r13'}):
                    value = state.regs.get(r)
                    if value is None or value == ('var', kept.get(r)): continue
                    if value[0] == 'compared': value = self.ordered(value)
                    elif r == 'ca': value = self.carry_of(value)
                    elif value[0] in ('fctiw', 'fctid'): raise Unsupported('a conversion that goes from step to step')
                    elif value[0] in ('s64', 'u64'): value = ('op64', '|', value, c64(0))
                    elif value[0] == 'bits': value = ('bitsd', value[1]) if r[0] == 'f' else value[1]
                    if value is None: continue
                    if r[0] == 'r' and wide(value) and r not in wide_ones: more.add(r)
                    new = Var(value, self.floating(value), None, 'load'); new.truth = r == 'ca'
                    lets.append(Let(new, value)); sets.append(Assign(variable(r), ('var', new)))
                out += lets + sets
            def live_at(label):
                if label == 'return': return {self.returns} if self.returns else set()
                return self.machine.takes.get(label[1], set()) if isinstance(label, tuple) and label[0] == 'tail' else self.live[label]
            def go(label):
                if label not in number: number[label] = len(number); todo.append(label)
                return [Assign(step, C(number[label]))]
            start = []
            move(entry, {r for r in self.live[self.f.address] if re.fullmatch(r'r([3-9]|10)|f([1-9]|1[0-3])', r)}, start)
            for label in todo:
                state, out = State(), []
                state.regs.update({f'{k}{n}': ('arg', f'{k}{n}') for k in 'rf' for n in range(14, 32)})
                state.regs['r1'], state.regs['r13'] = entry.regs['r1'] if label == self.f.address else ('sp', 0), ('arg', 'r13')
                for r in live_at(label):
                    if r in ('r1', 'r12', 'r13'): continue
                    v = ('var', variable(r))
                    state.regs[r] = ('compared', 's', v, C(0)) if r[:2] == 'cr' else v
                self.unread = {r: True for r in live_at(label) if re.fullmatch(r'r([3-9]|10)|f([1-9]|1[0-3])', r)}
                if label == 'return': out.append(self.give_back(state)); way = None
                elif isinstance(label, tuple) and label[0] == 'tail': self.direct(label[1], state, out, set(), tail=True); way = None
                else: way = self.block(label, state, out)
                if way is not None:
                    live = set().union(*(live_at(n) for n in way[-2:] if not isinstance(n, tuple) or n[0] in ('tail', 'after'))) if len(way) == 3 else live_at(way[0])
                    if len(way) == 3:
                        test = Var(way[0], False, None, 'load'); test.truth = True; out.append(Let(test, way[0]))
                        move(state, live, out); out.append(If(('var', test), go(way[1]), go(way[2])))
                    else: move(state, live, out); out += go(way[0])
                    out.append(Continue())
                steps.append(If(compare('==', 'u', ('var', step), C(number[label])), out, []))
            if not more - wide_ones:
                return start_of(kept) + start + [Let(step, C(number[self.f.address])), Loop(steps, {'head': None, 'outer': None})]
            wide_ones |= more
        raise Unsupported('steps that do not settle')

    def ordered(self, c):
        """how two values compare, as a number: less is -1, the same 0, more 1 (and 2 when one of them is no number)"""
        _, kind, x, y = c
        if kind in (None, 'same'): raise Unsupported('a comparison of two kinds')
        last = C(1) if kind != 'f' else ('sel', ('cmp', '>', 'f', x, y), C(1), C(2))
        return ('sel', ('cmp', '<', kind, x, y), C(-1), ('sel', ('cmp', '==', kind, x, y), C(0), last))

    # ---- running it
    def run(self, label, stop, state):
        out = []
        while True:
            if label == stop: return out, state
            loop = self.loops[-1] if self.loops else None
            if loop and label == loop['head'] and loop['started']:
                self.go_on(loop, state, out); return out, None
            if loop and label == loop['follow']:
                self.leave(loop, state, out); return out, None
            for outer in self.loops[:-1]:
                if label == outer['follow'] and self.small(label): continue          # a short return: repeated here
                if label == outer['follow']: self.leave(outer, state, out, Goto(outer)); outer['label'] = True; return out, None
                if label == outer['head'] and outer['started']:
                    self.go_on(outer, state, out); out[-1] = Goto(outer, True); outer['next'] = True; return out, None
            if label not in self.f.blocks: raise Unsupported(f'jumps to {label}')
            if label in self.bodies and not (loop and loop['head'] == label):
                label, state = self.loop(label, stop, state, out)
                if label is None: return out, None
                continue
            if loop: loop['started'] = True
            self.budget -= 1
            if self.budget < 0: raise Unsupported('too much code would be repeated')
            result = self.block(label, state, out)
            if result is None: return out, None
            if len(result) == 1: label = result[0]; continue
            condition, yes, no = result
            condition, yes, no = self.short_circuit(condition, yes, no, state, out)
            if condition[0] == 'c': label = yes if condition[1] else no; continue
            meet = self.join(yes, no, stop)
            if meet is None and stop is not None and (stop in self.reach(yes, self.ends()) or stop in self.reach(no, self.ends())): meet = stop
            self.keep_loads(state, out, meet)
            before = dict(self.unread)
            then, a = self.run(yes, meet, state.copy())
            left, self.unread = self.unread if a is not None else {}, before
            other, b = self.run(no, meet, state.copy())
            if b is not None:
                both = {**left, **self.unread}
                if 'result' in (left.get('f1'), self.unread.get('f1')) and a is not None and not (left.get('f1') and self.unread.get('f1')): del both['f1']          # one way called something that gives a number, the other did not: it is for nobody
                left = both
            self.unread = left          # a way that returned leaves nothing for what comes after
            if a is None and b is None: self.add_if(out, condition, then, other); return out, None
            if a is None:
                self.add_if(out, condition, then, []); out += other; state = b
            elif b is None:
                self.add_if(out, negate(condition), other, []); out += then; state = a
            else: state = self.merge(condition, then, a, other, b, meet, out)
            label = meet

    def add_if(self, out, condition, then, other):
        if not then and not other: return
        if not then: condition, then, other = negate(condition), other, []
        # the last thing a way does is return: what is on the other way needs no else
        if other and then and isinstance(then[-1], (Return, Break, Goto, Continue)): out.append(If(condition, then, [])); out += other
        elif other and isinstance(other[-1], (Return, Break, Goto, Continue)): out.append(If(negate(condition), other, [])); out += then
        else: out.append(If(condition, then, other))

    def keep_loads(self, state, out, meet): pass

    def merge(self, condition, then, a, other, b, meet, out):
        live = self.live[meet] if meet in self.live else set()
        state, made = State(given=a.given & b.given), {}
        pairs = [(('r', r), a.regs.get(r), b.regs.get(r)) for r in sorted(live | {'r1'} | self.wanted & state.given | (set(a.regs) & set(b.regs) & (set(self.unread) | {r for r, e in a.regs.items() if e == ('arg', r) == b.regs.get(r)})))]          # and what the caller gave, which a virtual method may look at
        pairs += [(('s', o), a.stack.get(o), b.stack.get(o)) for o in sorted(set(a.stack) & set(b.stack))]
        lets = []
        for (kind, key), x, y in pairs:
            if x is None or y is None: continue
            size = None
            if kind == 's':
                if x[0] != y[0]: continue
                size, x, y = x[0], x[1], y[1]
            def one(x, y):
                if x == y: return x
                carries = bool({x[0], y[0]} & {'subfc', 'sarcarry', 'carry'})
                if carries:
                    x, y = self.carry_of(x), self.carry_of(y)
                    if x is None or y is None: return None
                if x[0] == y[0] == 'compared' and {x[1], y[1]} == {'u', 's'}: return ('compared', 'same', one(x[2], y[2]), one(x[3], y[3]))          # good for a test of equality only
                if x[0] == y[0] and x[0] in ('bits', 's64', 'u64', 'fctiw', 'fctid') and (x[0] != 'bits' or self.floating(x[1]) == self.floating(y[1])): return (x[0], one(x[1], y[1]))
                if x[0] == y[0] == 'compared': return ('compared', x[1], one(x[2], y[2]), one(x[3], y[3])) if x[1] == y[1] else ('compared', None, x, y)
                if not then and not other:
                    nonlocal condition
                    if condition[0] != 'var' and self.has_calls(condition):          # its calls happen here, not where the value is used
                        var = Var(condition, loop=self.here()); var.truth = boolean(condition); out.append(Let(var, condition)); condition = ('var', var)
                    return select(condition, x, y)
                if (x, y) not in made:
                    var = Var(floating=self.floating(x) or self.floating(y), loop=self.here())
                    lets.append(Let(var, None)); then_, other_ = Assign(var, x), Assign(var, y)
                    var.arms = (then_, other_); var.wide = wide(x) or wide(y)
                    if carries: var.truth = True
                    made[x, y] = ('var', var)
                return made[x, y]
            value = one(x, y)
            if kind == 'r': state.regs[key] = value
            else: state.stack[key] = (size, value)
        for let in lets:
            then.append(let.var.arms[0]); other.append(let.var.arms[1])
        out += lets
        self.add_if(out, condition, then, other)
        return state

    def here(self): return self.loops[-1] if self.loops else None

    def floating(self, e):
        k = e[0]
        if k == 'arg': return e[1][0] == 'f'
        if k == 'call': return e[1].result == 'f1'
        if k == 'var': return e[1].floating
        if k in ('ld', 'posed'): return e[1] in ('f32', 'f64')
        if k == 'sel': return self.floating(e[2]) or self.floating(e[3])
        return k in ('fc', 'fop', 'i2d', 'single', 'fneg', 'fabs', 'fma', 'fsel', 'fsqrt', 'bitsf', 'bitsd', 'fctid', 'fctiw')

    def short_circuit(self, condition, yes, no, state, out):
        """`a || b` and `a && b`: a block that only works out the second half and shares one way out with the first"""
        while condition[0] != 'c':
            for shared, second, first in ((yes, no, condition), (no, yes, negate(condition))):
                b = self.f.blocks.get(second)
                if b is None or shared not in b.next or self.predecessors[second] != 1 or len(b.next) != 2 or second in self.bodies or second in self.ends(): continue
                if shared not in self.f.blocks and shared != 'return': continue
                trial, more = state.copy(), []
                saved, budget = dict(self.unread), self.budget
                result = self.block(second, trial, more)
                self.unread, self.budget = saved, budget
                if result is None or len(result) != 3: continue
                c2, y2, n2 = result
                if y2 != shared: c2, y2, n2 = negate(c2), n2, y2
                if y2 != shared or n2 == shared: continue
                if not self.can_inline(more, c2): continue
                made = {id(s.call) for s in more}          # a result that is needed again later has to be kept, not written into the condition
                later = self.live.get(shared, set()) | self.live.get(n2, set())
                kept = [e for r, e in trial.regs.items() if r in later] + [v[1] for v in trial.stack.values()]
                if any(x[0] == 'call' and id(x[1]) in made for e in kept for x in walk(e)): continue
                wanted = self.live.get(shared, set())
                if any(trial.regs.get(r) != state.regs.get(r) for r in wanted): continue
                state.regs, state.stack = trial.regs, trial.stack
                for s in more: s.call.inline = True
                condition, yes, no = ('or2', first, c2), shared, n2
                break
            else: return condition, yes, no
        return condition, yes, no

    def can_inline(self, statements, value):
        """can these calls be written inside the expression, evaluated in the same order?"""
        for s in statements:
            if not isinstance(s, Eval): return False
        for i, s in enumerate(statements):
            users = [x.call.args for x in statements[i + 1:]] + [[value]]
            uses = [sum(1 for e in u for x in walk(e) if x[0] == 'call' and x[1] is s.call) for u in users]
            if uses[0] != 1 or sum(uses) != 1: return False
            calls = {id(x[1]) for e in users[0] for x in walk(e) if x[0] == 'call' and not x[1].inline}
            if any(x[0] == 'ld' and not self.stable(x) for e in users[0] for x in walk(e) if not any(y[0] == 'call' and y[1] is s.call for y in walk(x))): return False
        return True

    # ---- loops
    def loop(self, head, stop, state, out):
        body = self.bodies[head]
        exits = [n for l in body for n in self.f.blocks[l].next if n not in body]
        exits += [self.f.blocks[n].next[0] for n in exits if n in self.f.blocks and len(self.f.blocks[n].next) == 1 and len(self.f.blocks[n].code) <= 2 and self.f.blocks[n].next[0] not in body]
        def ways(n): return sum(m == n or m in self.f.blocks and self.f.blocks[m].next == [n] for m in set(exits))
        targets = sorted({n for n in exits}, key=lambda n: (self.small(n) if n in self.f.blocks else True, bool(self.loops) and n not in self.bodies[self.loops[-1]['head']], -ways(n), self.rank.get(n, 1e9)))
        follow = targets[0] if targets else None
        if follow is not None and follow not in self.f.blocks: raise Unsupported('a loop that ends in a return')
        written = {r for l in body for i in self.f.blocks[l].code for r in self.writes(i)}
        effects = any(i.op in ('bl', 'bctrl') or i.op.startswith('st') for l in body for i in self.f.blocks[l].code)
        if effects: self.settle(state, out, self.live[head])
        slots = {o for l in body for i in self.f.blocks[l].code for o in self.stack_writes(i)}
        for r in written & self.live[head]:          # a conversion under way is done with before the next turn
            if state.regs.get(r, ('',))[0] in ('fctiw', 'fctid'): del state.regs[r]
        for o in slots:
            if o in state.stack and state.stack[o][1][0] in ('fctiw', 'fctid'): del state.stack[o]
        candidates = [('r', r) for r in sorted(written & self.live[head]) if state.regs.get(r) is not None] + [('s', o) for o in sorted(slots) if o in state.stack]
        leaving, budget, lost = {}, self.budget, set()
        for attempt in range(6):
            start = state.copy()
            for kind, key in lost: (start.regs if kind == 'r' else start.stack).pop(key, None)
            loop = {'lost': set(), 'head': head, 'follow': follow, 'started': False, 'vars': {}, 'changed': set(), 'exits': [], 'leaving': leaving, 'outer': self.here()}
            lets = []
            for kind, key in candidates:
                now = start.regs[key] if kind == 'r' else start.stack[key][1]
                var = Var(floating=self.floating(now), loop=loop, why='loop')
                loop['vars'][kind, key] = var; var.first = now; lets.append(Let(var, now))
                if kind == 'r': start.regs[key] = ('var', var)
                else: start.stack[key] = (start.stack[key][0], ('var', var))
            loop['kept'] = dict(start.stack)
            self.loops.append(loop); unread = dict(self.unread)
            try: code, end = self.run(head, None, start)
            finally: self.loops.pop()
            if end is not None: raise Unsupported('a loop that falls out')
            again = False
            if loop['lost']: lost |= loop['lost']; candidates = [c for c in candidates if c not in lost]; again = True
            constant = [c for c in candidates if c not in loop['changed']]
            if constant: candidates = [c for c in candidates if c in loop['changed']]; again = True
            if follow is not None:
                needed = dict(leaving)
                for r in sorted(self.live[follow]):
                    values = [e.regs.get(r) for e in loop['exits']]
                    if not values or any(v is None for v in values): continue
                    if ('r', r) in needed: continue
                    if all(v == values[0] for v in values) and not self.made_inside(values[0], loop): continue
                    needed['r', r] = self.left(values)
                later = {o for l in self.reach(follow, set()) for i in self.f.blocks[l].code for o in self.stack_reads(i)}
                for o in sorted(slots & later):
                    kept = [e.stack.get(o) for e in loop['exits']]
                    if not kept or any(v is None or v[0] != kept[0][0] for v in kept) or ('s', o) in needed: continue
                    if all(v == kept[0] for v in kept) and not self.made_inside(kept[0][1], loop): continue
                    needed['s', o] = self.left([v[1] for v in kept])
                if set(needed) != set(leaving): again = True
                leaving = needed
            if not again: break
            self.budget = budget
        else: raise Unsupported('a loop that does not settle')
        if code and isinstance(code[-1], Continue): code.pop()
        out += lets + [Let(v, None) for v in leaving.values()] + [Let(v.other, None) for v in leaving.values() if v.around == 'compared'] + [Loop(code, loop)]
        if follow is None or not loop['exits']: return None, None
        after = loop['exits'][0].copy()
        after.regs = {r: v for r, v in after.regs.items() if all(r in e.regs for e in loop['exits'])}          # what one way out does not know, nobody reads
        after.stack = {o: v for o, v in after.stack.items() if all(e.stack.get(o) == v for e in loop['exits']) and not self.made_inside(v[1], loop)}
        for (kind, key), var in leaving.items():
            now = ('compared', var.sign, ('var', var), ('var', var.other)) if var.around == 'compared' else (var.around, ('var', var)) if var.around else ('var', var)
            if kind == 'r': after.regs[key] = now
            else: after.stack[key] = (loop['exits'][0].stack[key][0], now)
        return follow, after

    def writes(self, i): return i.writes | (VOLATILE if i.op == 'bctrl' or i.op == 'bl' and not save_helper(i.target or 0) else set())

    def stack_reads(self, i):
        if i.op.startswith('l') and i.args and i.args[-1].endswith('(r1)'): return [i.memory(i.args[-1])[0]]
        return []

    def stack_writes(self, i):
        if i.op.startswith('st') and i.args[-1].endswith('(r1)'): return [i.memory(i.args[-1])[0]]
        return []

    def made_inside(self, e, loop):
        def within(x):
            while x is not None:
                if x is loop: return True
                x = x.get('outer')
            return False
        for x in walk(e):
            if x[0] == 'call' and within(x[1].loop): return True
            if x[0] == 'var' and within(x[1].loop) and x[1] not in loop['vars'].values(): return True
            if x[0] == 'ld' and not self.stable(x): return True
        return False

    def go_on(self, loop, state, out):
        moves = []
        for (kind, key), var in loop['vars'].items():
            now = state.regs.get(key) if kind == 'r' else state.stack.get(key, (0, None))[1]
            if now is None: loop['lost'].add((kind, key)); continue          # nothing reads it: the way round goes without it
            if now != ('var', var): loop['changed'].add((kind, key)); moves.append((var, now))
        # what a turn forgets of the frame (a call or a computed address may have changed it) isn't known when the next one begins
        for o, was in loop['kept'].items():
            if ('s', o) not in loop['vars'] and self.escaped and self.escaped[0] <= o < self.f.frame and state.stack.get(o) != was: loop['lost'].add(('s', o))
        # all of them change at once: a value that needs another variable's old one has to go first
        while moves:
            for i, (var, value) in enumerate(moves):
                if not any(x == ('var', var) for v, e in moves if v is not var for x in walk(e)): break
            else:
                var, value = moves[0]; old = Var(('var', var), var.floating, loop); out.append(Let(old, ('var', var)))
                moves = [(v, self.replace(e, ('var', var), ('var', old)) if v is not var else e) for v, e in moves]; continue
            out.append(Assign(var, value)); moves.pop(i)
        out.append(Continue())

    def replace(self, e, a, b): return b if e == a else rebuild(e, lambda x: self.replace(x, a, b))

    def left(self, values):
        """a variable for what a loop leaves behind; a conversion under way is kept as the number it was made from"""
        kinds = {v[0] for v in values}
        if kinds == {'compared'} and len({v[1] for v in values}) == 1 and values[0][1]:          # a comparison under way: what is compared
            var = Var(floating=values[0][1] == 'f', loop=self.here(), why='left')
            var.other = Var(floating=values[0][1] == 'f', loop=self.here(), why='left'); var.other.around = None
            var.around = 'compared'; var.sign = values[0][1]
            return var
        around = values[0][0] if len(kinds) == 1 and values[0][0] in ('fctiw', 'fctid', 'bits', 's64', 'u64') else None
        var = Var(floating=self.floating(values[0][1] if around else values[0]), loop=self.here(), why='left')
        var.around = around
        return var

    def leave(self, loop, state, out, way=None):
        loop['exits'].append(state.copy())
        for (kind, key), var in loop['leaving'].items():
            value = state.regs[key] if kind == 'r' else state.stack[key][1]
            if var.around and value[0] != var.around: raise Unsupported('a loop left with different kinds of numbers')
            if var.around == 'compared': out += [Assign(var, value[2]), Assign(var.other, value[3])]
            else: out.append(Assign(var, value[1] if var.around else value))
        out.append(way or Break())

    # ---- memory
    def stable(self, load):
        """memory that does not change while a function runs: the game's constants and the globals that hold its objects"""
        a = load[2]
        return a[0] == 'c' and 0x82000000 <= a[1] < 0x821E0000 or a[0] == 'c' and 0x82C10000 <= a[1] < 0x82D18000 and a[1] not in self.written_globals() and self.global_stable(a[1])

    def global_stable(self, address): return True

    def written_globals(self):
        """the globals that the function itself writes: what it read of them before is the old value"""
        if not hasattr(self, 'own_globals'):
            self.own_globals = set()
            for b in self.f.blocks.values(): self.globals_of(b, {})
            upper = {i.args[0]: int(i.args[1]) << 16 for b in self.f.blocks.values() for i in b.code if i.op == 'lis'}          # the upper half may have been loaded in a block before
            for b in self.f.blocks.values(): self.globals_of(b, dict(upper))
        return self.own_globals

    def globals_of(self, block, known):
        for i in block.code:
            m = re.fullmatch(r'(-?\d+)\((r\d+)\)', i.args[1]) if i.op in STORED and len(i.args) > 1 else None
            if m and m[2] in known: self.own_globals.add((known[m[2]] + int(m[1])) & 0xFFFFFFFF)
            made = None
            if i.op == 'lis': made = int(i.args[1]) << 16
            elif i.op == 'addi' and i.args[1] in known: made = known[i.args[1]] + int(i.args[2])
            for r in i.writes: known.pop(r, None)
            if made is not None: known[i.args[0]] = made

    def loads(self, e): return any(x[0] == 'ld' and not self.stable(x) for x in walk(e))

    def settle(self, state, out, live, only_stack=False):
        """something is about to change memory: what registers hold of it is kept in variables"""
        live = set(live) | self.wanted & state.given
        made = {}
        def fix(e):
            if not self.loads(e): return e
            if e[0] == 'compared': return ('compared', e[1], fix(e[2]), fix(e[3]))
            if e[0] in ('s64', 'u64', 'fctiw', 'fctid', 'bits', 'seedtimes', 'seedplus'): return (e[0], fix(e[1]))
            if e[0] in ('subfc', 'sarcarry', 'carry'): return (e[0], *[fix(x) if isinstance(x, tuple) else x for x in e[1:]])
            if only_stack and not any(x[0] == 'ld' and any(y[0] == 'sp' for y in walk(x[2])) for x in walk(e)): return e
            if e not in made:
                made[e] = Var(e, self.floating(e), self.here(), 'load'); out.append(Let(made[e], e))
            return ('var', made[e])
        for r, e in list(state.regs.items()):
            if r in live or r[:2] == 'cr' or r == 'ca': state.regs[r] = fix(e)
            elif self.loads(e) and (not only_stack or any(x[0] == 'ld' and any(y[0] == 'sp' for y in walk(x[2])) for x in walk(e))): del state.regs[r]
        for o, (size, e) in list(state.stack.items()): state.stack[o] = (size, fix(e))

    def private(self, offset):
        """a place in the frame that only this function sees (no address of it is taken)"""
        below = [b for b in self.escaped if b <= offset]
        if not below: return True
        return False

    def part(self, state, o, width):
        """one or two bytes of a larger value that was stored in the frame (a rounded number, of which the caller wants the lowest byte), or None"""
        at = next((o - d for d in range(1, 8) if o - d in state.stack and BYTES[state.stack[o - d][0]] >= d + width), None)
        if at is None: return None
        kept, value = state.stack[at]
        if kept == 'f64' and value[0] == 'fctid': kept, value = 'u64', ('d2l', value[1])
        elif kept == 'f64' and value[0] == 'fctiw' and o - at >= 4: kept, value, at = 'u32', ('d2i', value[1]), at + 4
        behind = 8 * (BYTES[kept] - (o - at) - width)                    # bits after the wanted ones
        if kept == 'u64' and behind < 32: value, kept = self.low(value) if value[0] != 'd2l' else ('low32', value), 'u32'
        if kept not in ('u32', 'u16', 'u64'): raise Unsupported(f'a part of a value stored as {kept}')
        if behind: value = ('shr64' if kept == 'u64' else 'shr', value, C(behind))
        return ('and', value, C((1 << 8 * width) - 1))

    def load(self, state, size, address, out):
        if address[0] == 'sp' and self.raw:
            kept = state.stack.get(address[1])
            return kept[1] if kept and kept[0] == size else ('ld', size, address)
        if address[0] == 'sp':
            o = address[1]
            if o in state.stack:
                kept, value = state.stack[o]
                if kept == size: return value
                if kept == 'u64' and size == 'f64': return ('bits', value)
                if kept == 'f64' and size == 'u64': return ('d2l', value[1]) if value[0] == 'fctid' else ('bits', value)
                if kept == 'u32' and size == 'f32': return ('bitsf', value)
                if kept == 'f32' and size == 'u32': return ('bitsi', value)
            if size == 'u64' and o in state.stack and o + 4 in state.stack and state.stack[o][0] == state.stack[o + 4][0] == 'u32': return ('pair', state.stack[o][1], state.stack[o + 4][1])
            if size in ('u8', 'u16') and o not in state.stack:
                part = self.part(state, o, BYTES[size])
                if part: return part
            if size == 'u8' and o < self.f.frame and o not in state.stack and not self.pointed_at(o) and not self.set_somewhere(o) and not self.set_through_pointer(o): return C(0)          # never set: the empty allocator the library hands around
            if size == 'u32' and o in state.stack and state.stack[o][0] == 'u64':          # the upper half of two words copied together
                x = state.stack[o][1]
                return ('ld', 'u32', x[2]) if x[0] == 'ld' and x[1] == 'u64' else ('shr64', x, C(32))
            for d in (4,):
                if size == 'u32' and o - d in state.stack and state.stack[o - d][0] == 'f64' and state.stack[o - d][1][0] == 'fctiw': return ('d2i', state.stack[o - d][1][1])
                if size == 'u32' and o - d in state.stack and state.stack[o - d][0] == 'f64' and state.stack[o - d][1][0] == 'fctid': return ('low32', ('d2l', state.stack[o - d][1][1]))
                if size == 'u32' and o - d in state.stack and state.stack[o - d][0] == 'u64': return self.lower_half(state.stack[o - d][1])
            if o >= self.f.frame + 0x50 and self.f.address in self.poses(): return ('posed', size, o - self.f.frame - 0x50)
            if o >= self.f.frame:                                   # an argument that did not fit in the registers
                at = o - self.f.frame - 0x10
                index, inside = divmod(at, 8)
                if index >= 8 and size in ('u32', 'f32') and inside in (0, 4) and index in self.pairs(self.f.address):          # a structure of two words, handed over as it is
                    self.incoming = max(getattr(self, 'incoming', 0), index + 1)
                    half = ('low32', ('arg', f's{index}')) if inside else ('shr64', ('arg', f's{index}'), C(32))
                    return half if size == 'u32' else ('bitsf', half)
                if index >= 8 and inside == {'u32': 4, 'u8': 7, 'u16': 6, 'f32': 4, 'f64': 0, 'u64': 0}[size]:
                    self.incoming = max(getattr(self, 'incoming', 0), index + 1)
                    given = ('arg', f'{"f" if size[0] == "f" else ""}s{index}')
                    # a caller stores only the byte or half word: what is above it in the slot is left over from something else
                    return narrow(given, 8 * BYTES[size]) if size in ('u8', 'u16') else given
                raise Unsupported('an argument on the stack in an unexpected place')
            if size == 'u32' and state.stack.get(o, ('',))[0] in ('u8', 'u16'):          # put together from smaller parts; what was not written is nothing
                value, at = C(0), 0
                while at < 4:
                    kept, part = state.stack.get(o + at, ('u8', C(0)))
                    wide_ = {'u8': 1, 'u16': 2}.get(kept)
                    if wide_ is None: raise Unsupported('a word of parts that overlap')
                    part = ('and', part, C(0xFF if wide_ == 1 else 0xFFFF))
                    shift = 32 - 8 * (at + wide_)
                    part = ('shl', part, C(shift)) if shift else part
                    value = part if value == C(0) else ('or', value, part)
                    at += wide_
                return value
            if size == 'u64' and state.stack.get(o, ('',))[0] in ('u8', 'u16') and state.stack.get(o + 4, ('',))[0] in ('u8', 'u16', 'u32', 'f32'):
                return ('pair', self.load(state, 'u32', address, out), self.load(state, 'u32', ('sp', o + 4), out))
            if size == 'u64' and state.stack.get(o, ('',))[0] == 'u32' and not self.private(o + 4): return ('pair', state.stack[o][1], ('ld', 'u32', ('sp', o + 4)))
            if size == 'u64' and o in state.stack and o + 4 in state.stack and state.stack[o][0] == state.stack[o + 4][0] == 'f32' and self.f.address in self.whole_vectors: return ('pair', ('bitsi', state.stack[o][1]), ('bitsi', state.stack[o + 4][1]))
            if size == 'u64' and o in state.stack and state.stack[o][0] == 'f32': return ('nothing',)          # half of it was never written: a floating point argument's own bits, which its callee takes from f1
            if self.private(o): raise Unsupported(f'reads a place of the frame ({o}) that was not written as {size}')
        if address[0] == 'c' and size in ('f32', 'f64') and address[1] < 0x821E0000: return self.float_constant(size, address[1])
        found = self.read_property(size, address, out)
        if found:                                                # what the two calls gave is nowhere any more
            lost = [x[1] for x in walk(address) if x[0] == 'call']
            for r in [r for r, v in state.regs.items() if isinstance(v, tuple) and any(x[0] == 'call' and any(x[1] is c for c in lost) for x in walk(v))]: del state.regs[r]
            return found
        return ('ld', size, address)

    def set_somewhere(self, o):
        """does the function itself store something at a place of its frame? A call may have made us forget what"""
        for b in self.f.blocks.values():
            for i in b.code:
                if i.op not in STORED: continue
                m = re.fullmatch(r'(-?\d+)\(r1\)', i.args[1])
                if m and int(m[1]) <= o < int(m[1]) + STORED[i.op]: return True
        return False

    def set_through_pointer(self, o):
        """was it stored to by an address that a register held, alone or with an index into the object it lies in?"""
        return o in self.reached or any(b <= o and not any(b < e <= o for e in self.escaped) for b in self.indexed)

    def pointed_at(self, o):
        """is the address of the object that it begins, or of one that begins less than two words before, handed on? (a function that
        returns a position and a yes or no fills in both)"""
        starts = {str(o - k) for k in range(2 * 4)}
        return any(i.op == 'addi' and i.args[1] == 'r1' and i.args[2] in starts and i.args[0] != 'r1' for b in self.f.blocks.values() for i in b.code)

    def origin(self, e):
        """an expression with the variables that only keep a value replaced by that value"""
        if e[0] == 'var' and e[1].init is not None: return self.origin(e[1].init)
        if e[0] == 'var' and hasattr(e[1], 'arms'):
            a, b = (self.origin(x.value) for x in e[1].arms)
            if a == b: return a
        return rebuild(e, self.origin)

    def lower_half(self, e):
        """the second of two words that were stored together; that a variable holds both may only show later"""
        found = self.low(e)
        return ('low32', e) if found is e and e[0] in ('var', 'sel') and any(x[0] == 'var' and not x[1].floating for x in walk(e)) else found

    def low(self, e):
        if e[0] in ('s64', 'u64'): e = e[1]
        if e[0] == 'ld' and e[1] == 'u64': return ('ld', 'u32', add(e[2], C(4)))
        if e[0] == 'c64': return C(e[1])
        return ('low32', e) if wide(e) else e

    def float_constant(self, size, address):
        global IMAGE
        if IMAGE is None:
            from decomp import WORK
            IMAGE = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
        raw = IMAGE[address - 0x82000000:address - 0x82000000 + (4 if size == 'f32' else 8)]
        return ('fc', struct.unpack('>f' if size == 'f32' else '>d', raw)[0], size)

    def store(self, state, size, address, value, out, live):
        if size == 'f64' and value[0] == 'fctiw' and self.raw: size, address, value = 'u32', add(address, C(4)), ('d2i', value[1])
        if address[0] == 'sp' and self.raw:
            o = address[1]
            if value[0] == 'arg' and re.fullmatch(r'[rf](1[4-9]|2\d|3[01])', value[1]) and size in ('u64', 'f64'): state.stack[o] = (size, value); return          # a register kept for the caller
            self.sizes[o] = size
        elif address[0] == 'sp':
            o = address[1]; self.outgoing.add(o); self.reached.add(o)
            width = {'u8': 1, 'u16': 2, 'u32': 4, 'f32': 4}.get(size, 8)
            for k in [k for k, (s, _) in state.stack.items() if k < o + width and o < k + {'u8': 1, 'u16': 2, 'u32': 4, 'f32': 4}.get(s, 8)]: del state.stack[k]
            if value[0] == 'arg' and re.fullmatch(r'[rf](1[4-9]|2\d|3[01])', value[1]) and size in ('u64', 'f64'): state.stack[o] = (size, value); return
            if size in ('u8', 'u16'): value = narrow(value, int(size[1:]))
            if self.private(o) or o >= self.f.frame and not any(self.f.frame <= b <= o for b in self.escaped) or o < 0: state.stack[o] = (size, value); return
            if size in ('u64', 'f64') and value[0] in ('s64', 'u64', 'fctiw', 'fctid'): state.stack[o] = (size, value); return      # a number on its way between the two kinds of register
            self.settle(state, out, set(live) | set(self.unread), only_stack=True)
            if self.simple(value): state.stack[o] = (size, value)
            out.append(Store(size, address, value)); return
        if size == 'f64' and value[0] == 'fctid': size, value = 'u64', ('d2l', value[1])          # a whole number that goes to memory from a floating point register
        self.settle(state, out, set(live) | set(self.unread))         # what no code reads may be for a virtual call
        self.indexed |= {x[1] for x in walk(self.origin(address)) if x[0] == 'sp'}
        if self.into_frame(address):          # somewhere in an object of the frame: what is known of its places may no longer hold
            for o in [o for o, (_, e) in state.stack.items() if self.escaped and self.escaped[0] <= o < self.f.frame and e[0] not in ('s64', 'u64', 'fctiw', 'fctid')]: del state.stack[o]
        out.append(Store(size, address, value))

    def into_frame(self, e, seen=()):
        """is an address made from one of the function's own frame?"""
        for x in walk(e):
            if x[0] == 'sp': return True
            if x[0] == 'var' and x[1] not in seen:
                values = [v for v in (x[1].init, getattr(x[1], 'first', None), *(arm.value for arm in getattr(x[1], 'arms', ()))) if v is not None]
                if any(self.into_frame(v, (*seen, x[1])) for v in values): return True
        return False

    HEAVY = 60                       # parts of an expression from which on it gets a variable of its own: used twice, and that twice, it would grow without end

    def heavy(self, e):
        if e[0] in ('s64', 'u64', 'bits', 'single'): return False
        if e[0] in ('sp', 'compared', 'subfc', 'sarcarry', 'carry', 'fctiw', 'fctid', 'seedtimes', 'seedplus', 'seeds', 'var', 'arg', 'call'): return False
        return sum(1 for _ in itertools.islice(walk(e), self.HEAVY + 1)) > self.HEAVY

    def simple(self, e): return all(x[0] != 'ld' or self.stable(x) for x in walk(e))

    def second_is_set(self, code, k):
        for i in reversed(code[:k]):
            if i.op in ('bl', 'bctrl'): return False
            if 'r4' in i.writes: return True
        return False

    # ---- one block
    def block(self, label, state, out):
        b, regs = self.f.blocks[label], state.regs
        after = [None] * len(b.code)
        now = set()
        for n in b.next:
            if n == 'return': now |= {self.returns} if self.returns else set()
            elif isinstance(n, tuple) and n[0] == 'tail': now |= self.machine.takes.get(n[1], set())
            else: now |= self.live[n]
        if not b.next: now = {self.returns} if self.returns else set()
        for k in range(len(b.code) - 1, -1, -1):
            after[k] = now
            if b.code[k].op == 'bctrl' and self.second_is_set(b.code, k): now = now | {'r4'}          # the object, when the result's place comes first
            now = self.machine.before(b.code[k], now, self.f, {self.returns} if self.returns else set())
        for k, i in enumerate(b.code):
            op, a = i.op, i.args
            if op in CONDITIONS:
                condition = self.condition(op, state, a)
                return condition, b.next[0], b.next[1]
            if op in ('bdz', 'bdnz', 'bdzf', 'bdnzf'):
                count = add(state.regs['ctr'], C(-1)); state.regs['ctr'] = count
                condition = compare('==' if op.startswith('bdz') else '!=', 's', count, C(0))
                if op.endswith('f'):
                    field, kind, x, y = state.regs.get(a[0].split('+')[0].replace('4*', ''), (None,) * 4)
                    if not a[0].endswith('+eq') or field is None: raise Unsupported(i.text)
                    test = compare('!=', kind, x, y)
                    condition = condition if test == C(1) else ('and2', test, condition)
                return condition, b.next[0], b.next[1]
            if op.endswith('lr') and op[:-2] in CONDITIONS:
                condition = self.condition(op[:-2], state, a)
                out_return = [self.give_back(state)]
                self.add_if(out, condition, out_return, []); return (b.next[1],)
            if op == 'b':
                if b.next: return (b.next[0],)
                if save_helper(i.target): out.append(self.give_back(state)); return None
                self.direct(i.target, state, out, set(), tail=True); return None
            if op == 'bl' and i.target in THROWS:
                self.step(i, state, out, set()); out.append(Return(C(0) if self.returns else None)); return None
            if op == 'blr': out.append(self.give_back(state)); return None
            if op == 'bctr': self.indirect(state, out, set(), tail=True); return None
            self.step(i, state, out, after[k])
        if not b.next:                                           # the last call does not come back
            out.append(Return(C(0) if self.returns == 'r3' else ('fc', 0.0, 'f64') if self.returns else None)); return None
        return (b.next[0],)

    def give_back(self, state):
        if not self.returns: return Return(None)
        value = state.regs.get(self.returns)
        if value is None: raise Unsupported('returns a value it did not work out')
        return Return(self.as_bits(value))

    def condition(self, op, state, args):
        field = next((x for x in args if x.startswith('cr')), 'cr0')
        c = state.regs.get(field)
        if c is None or c[0] != 'compared' or c[1] is None: raise Unsupported('a branch on an unknown comparison')
        _, kind, x, y = c
        if kind == 'same':
            if op not in ('beq', 'bne'): raise Unsupported('a branch on an unknown comparison')
            kind = 'u'
        if kind == 'f':
            test = {'beq': '==', 'bne': '!=', 'blt': '<', 'bgt': '>'}.get(op)
            if test: return ('cmp', test, 'f', x, y)
            return ('not1', ('cmp', {'bge': '<', 'ble': '>'}[op], 'f', x, y))
        return compare({'beq': '==', 'bne': '!=', 'blt': '<', 'bge': '>=', 'bgt': '>', 'ble': '<='}[op], kind, x, y)

    def step(self, i, state, out, live):
        self.site = id(i)
        op, a, regs = i.op, i.args, state.regs
        def R(name):
            if name == '0': return C(0)
            if name not in regs and self.raw and int(name[1:]) < 1000: return ('fc', 0.0, 'f64') if name[0] == 'f' else C(0)          # never set on this way
            if name not in regs: raise Unsupported(f'{i.text}: {name} holds nothing known')
            return regs[name]
        def put(value, name=None):
            if value[0] in ('s64', 'u64', 'bits') and self.heavy(value[1]):          # the conversion stays in sight
                variable = Var(value[1], self.floating(value[1]), self.here(), 'load'); out.append(Let(variable, value[1])); value = (value[0], ('var', variable))
            elif self.heavy(value):
                variable = Var(value, self.floating(value), self.here(), 'load'); variable.truth = boolean(value); out.append(Let(variable, value)); value = ('var', variable)
            regs[name or a[0]] = value
        if op in ('mr', 'fmr') and a[0] == a[1]: return
        if op in ('twllei', 'twlgei', 'tdllei', 'tdlgei', 'twi', 'mflr', 'mtlr', 'nop', 'lwsync', 'sync', 'dcbt'): return
        if op == 'bl':
            if save_helper(i.target): return
            self.instruction = i
            self.direct(i.target, state, out, live); return
        if op == 'bctrl': self.indirect(state, out, live); return
        if op == 'stwu':
            if a[0] == 'r1': regs['r1'] = ('sp', 0); return
            for r in i.reads: self.unread.pop(r, None)
            offset, base = i.memory(a[1])
            address = add(R(base), C(offset))
            self.store(state, 'u32', address, R(a[0]), out, live); regs[base] = address; return
        spilled = op in ('stfs', 'stfd') and i.memory(a[1])[1] == 'r1'           # kept for later: still there for this call
        if op in ('stfs', 'stfd') and not spilled:           # the last of several equal arguments, noted down as well: colour(x, x, x, x)
            before = f'f{int(a[0][1:]) - 1}'
            spilled = before in self.unread and a[0] in self.unread and before in regs and regs[before] == regs.get(a[0])
        twice = op in ('fmr', 'mr') and a[0][0] == a[1][0] and all(re.fullmatch(r'r([4-9]|10)|f([1-9]|1[0-3])', r) for r in a) and int(a[0][1:]) < int(a[1][1:])          # the same value for two arguments: scale(x, x, x)
        for r in i.reads:
            if not (spilled and r == a[0]) and not twice: self.unread.pop(r, None)
        if op in ('sradi', 'cmpdi', 'cmpldi', 'cmpd', 'cmpld', 'divd', 'divdu', 'mulhd', 'mulhdu', 'mulld', 'fcfid', 'neg64'):
            for r in i.reads:
                x = regs.get(r, ('',))
                if x[0] == 'bits': x = x[1]
                if x[0] == 'call' and not wide(x) and x[1].result == 'r3' and x[1].kind in ('virtual', 'direct') and x[1].site is not None: raise LongResult(x[1].site)
        self.compute(i, op, a, R, put, state, out, live)
        for r in i.writes:
            if re.fullmatch(r'r([3-9]|10)|f([1-9]|1[0-3])', r): self.unread[r] = True
        state.given |= i.writes
        if 'ca' in i.reads and self.carrier: self.unread.pop(self.carrier, None)              # that difference was only made for its carry
        if 'ca' in i.writes: self.carrier = a[0] if op.rstrip('.') in ('subfic', 'subfc', 'addic', 'addc') and 'ca' not in i.reads else None
        elif self.carrier in i.writes: self.carrier = None
    carrier = None

    LOADS = {'lwz': 'u32', 'lbz': 'u8', 'lhz': 'u16', 'lha': 's16', 'lfs': 'f32', 'lfd': 'f64', 'ld': 'u64', 'lwa': 's32'}
    STORE = {'stw': 'u32', 'stb': 'u8', 'sth': 'u16', 'stfs': 'f32', 'stfd': 'f64', 'std': 'u64'}

    def compute(self, i, op, a, R, put, state, out, live):
        dotted, op = op.endswith('.'), op.rstrip('.')
        if op.startswith('atomic'): self.atomic(op, a, state, out, live, put); return
        if op.endswith('u') and op[:-1] in self.LOADS or op == 'ldu':
            offset, base = i.memory(a[1])
            address = add(R(base), C(offset)); value = self.load(state, self.LOADS[op[:-1]], address, out); state.regs[base] = address; put(value); return
        if op.endswith('u') and op[:-1] in self.STORE:
            offset, base = i.memory(a[1])
            address = add(R(base), C(offset)); value = R(a[0])
            state.regs[base] = address
            self.store(state, self.STORE[op[:-1]], address, value, out, set(live) | {base}); return
        if op in ('lwzux', 'lbzux', 'lhzux', 'lfsux', 'stwux', 'stbux', 'sthux', 'stfsux'):
            address = add(R(a[1]), R(a[2])); state.regs[a[1]] = address
            plain = op[:-2] if op[0] == 's' else op[:-2]
            if op[0] == 'l': put(self.load(state, self.LOADS[plain], address, out)); return
            self.store(state, self.STORE[plain], address, R(a[0]), out, set(live) | {a[1]}); return
        if op in self.LOADS:
            offset, base = i.memory(a[1])
            if a[0] == 'r13' or a[0] == 'r12' and base == 'r1': put(('arg', a[0])); return
            put(self.load(state, self.LOADS[op], add(R(base), C(offset)) if base != 'r0' else C(offset), out)); return
        if op in self.STORE:
            offset, base = i.memory(a[1])
            if a[0] == 'r12': return
            address = add(R(base), C(offset))
            value = R(a[0])
            self.store(state, self.STORE[op], address, value, out, live); return
        if op == 'lwzu':
            offset, base = i.memory(a[1])
            address = add(R(base), C(offset)); value = self.load(state, 'u32', address, out); state.regs[base] = address; put(value); return
        if op == 'stfiwx':
            self.store(state, 'u32', add(R(a[1]), R(a[2])), ('d2i', R(a[0])[1]) if R(a[0])[0] == 'fctiw' else ('low32', ('d2l', R(a[0])[1])) if R(a[0])[0] == 'fctid' else self.refuse(i.text), out, live); return
        if op == 'mulld' and RANDOM in (R(a[1]), R(a[2])): put(('seedtimes', R(a[2]) if R(a[1]) == RANDOM else R(a[1]))); return
        if op == 'addi' and R(a[1])[0] == 'seedtimes' and a[2] == '11': put(('seedplus', R(a[1])[1])); return
        if op == 'clrldi' and a[2] == '16' and R(a[1])[0] == 'seedplus': put(('seeds', R(a[1])[1])); return
        if op == 'rldicr' and R(a[1])[0] in ('c', 'c64') and whole(R(a[1])) is not None:          # a bit or two far up in 64
            n, by, last = whole(R(a[1])) & (1 << 64) - 1, int(a[2]), int(a[3])
            put(c64(((n << by | n >> (64 - by)) & (1 << 64) - 1) >> (63 - last) << (63 - last))); return
        if op == 'rldicr' and int(a[2]) + int(a[3]) == 63:
            x = R(a[1])
            if x[0] == 's64' and x[1][0] == 'shr64': x = x[1]
            if x[0] == 'shr64': x = ('u64', x)
            if x[0] != 'op64' and (wide(x) or x[0] in ('u64', 's64')): put(('shl64', x, C(int(a[2])))); return
        if op == 'sradi' and wide(R(a[1])) and R(a[1])[0] != 'op64':
            x = R(a[1]); put(('shr64', x, C(int(a[2])))); state.regs['ca'] = ('sarcarry', x, int(a[2])); return
        if op == 'rldimi' and a[2:] == ['32', '0']: put(('pair', R(a[1]), R(a[0]))); return
        if op == 'rldicr' and a[2:] == ['32', '63']: put(('pair', R(a[1]), C(0))); return
        if op in ('lwzx', 'lbzx', 'lhzx', 'lfsx', 'lfdx', 'lhax', 'ldx', 'lwax'):
            address = add(R(a[1]), R(a[2])) if a[1] not in ('0', 'r0') else R(a[2])
            put(self.load(state, {'lwzx': 'u32', 'lbzx': 'u8', 'lhzx': 'u16', 'lfsx': 'f32', 'lfdx': 'f64', 'lhax': 's16', 'ldx': 'u64', 'lwax': 's32'}[op], address, out)); return
        if op in ('stwx', 'stbx', 'sthx', 'stfsx', 'stfdx', 'stdx'):
            address = add(R(a[1]), R(a[2])) if a[1] not in ('0', 'r0') else R(a[2])
            self.store(state, {'stwx': 'u32', 'stbx': 'u8', 'sthx': 'u16', 'stfsx': 'f32', 'stfdx': 'f64', 'stdx': 'u64'}[op], address, R(a[0]), out, live); return
        self.now_regs = state.regs
        if self.long_step(op, a, R, put):
            if dotted: state.regs['cr0'] = ('compared', 's', state.regs[a[0]], C(0))
            return
        if op in SHORT:
            inner = R
            def R(name):
                e = inner(name)
                return self.low(e) if e[0] in ('op64', 'c64') or wide(e) and e[0] in ('ld', 'call', 'var') else e
        if op == 'mr': put(R(a[1]))
        elif op == 'li': put(C(int(a[1])))
        elif op == 'lis': put(C(int(a[1]) << 16))
        elif op in ('addi', 'addis'):
            n = int(a[2]) << (16 if op == 'addis' else 0)
            if a[0] == 'r1': regs_after = state.regs; regs_after['r1'] = ('sp', self.f.frame); return
            put(add(R(a[1]), C(n)))
        elif op in ('ori', 'oris', 'xori', 'xoris', 'andi', 'andis'):
            n = int(a[2]) << (16 if op.endswith('is') else 0)
            x, kind = R(a[1]), {'o': 'or', 'x': 'xor', 'a': 'and'}[op[0]]
            if x[0] == 'c': put(C({'or': x[1] | n, 'xor': x[1] ^ n, 'and': x[1] & n}[kind]))
            elif n == 0 and kind != 'and': put(x)
            elif kind == 'xor' and n == 1 and boolean(x): put(negate(x))
            else: put((kind, x, C(n)))
        elif op == 'add' and 'shl64' in (R(a[1])[0], R(a[2])[0]):
            x, y = R(a[1]), R(a[2]); put(('sum64', x, y) if x[0] == 'shl64' else ('sum64', y, x))
        elif op == 'add': put(add(R(a[1]), R(a[2])))
        elif op == 'subf' and wide(R(a[1])) and wide(R(a[2])): put(('sub64', R(a[2]), R(a[1])))
        elif op == 'subf': put(self.sub(R(a[2]), R(a[1])))
        elif op == 'neg': put(C(-R(a[1])[1]) if R(a[1])[0] == 'c' else ('neg', R(a[1])))
        elif op == 'not': put(('not', R(a[1])))
        elif op == 'mulli': put(('mul', R(a[1]), C(int(a[2]))))
        elif op == 'mullw': put(('mul', R(a[1]), R(a[2])))
        elif op == 'mulhw': put(('mulhigh', R(a[1]), R(a[2])))
        elif op == 'rotlwi' and R(a[1])[0] == 'c': put(C((R(a[1])[1] << int(a[2]) | R(a[1])[1] >> (32 - int(a[2]))) & MASK))
        elif op == 'rotlwi' and int(a[2]) == 0: put(self.low(R(a[1])) if wide(R(a[1])) else R(a[1]))          # a copy
        elif op == 'rotlwi': put(('rotl', R(a[1]), C(int(a[2]))))
        elif op == 'eqv': put(('not', ('xor', R(a[1]), R(a[2]))))
        elif op == 'orc':
            x, y = R(a[1]), R(a[2])
            put(('sign', ('cmp', '<=', 's', x, C(0))) if y == ('neg', x) else ('or', x, ('not', y)))
        elif op == 'subfc': state.regs['ca'] = ('subfc', R(a[1]), R(a[2])); put(self.sub(R(a[2]), R(a[1])))
        elif op == 'adde':
            # the high bits of both and the carry of their difference: is one at most the other?
            carry, parts = state.regs.get('ca'), {R(a[1]), R(a[2])}
            x, y = carry[1:] if carry and carry[0] == 'subfc' else (C(0), C(0))
            top = lambda e: C(e[1] >> 31) if e[0] == 'c' else ('shr', e, C(31))
            spread = lambda e: C(-(e[1] >> 31)) if e[0] == 'c' else ('sar', e, C(31))
            if carry and carry[0] == 'subfc' and parts == {top(x), spread(y)}: put(('cmp', '<=', 's', x, y))
            else: put(add(add(R(a[1]), R(a[2])), self.carried(state, i)))
        elif op == 'divw': put(('sdiv', R(a[1]), R(a[2])))
        elif op == 'divwu': put(('udiv', R(a[1]), R(a[2])))
        elif op in ('and', 'or', 'xor'):
            x, y = R(a[1]), R(a[2])
            if op == 'and':
                for m, v in ((x, y), (y, x)):
                    if m[0] == 'sel' and {m[2], m[3]} == {C(0), C(-1)}:
                        put(select(m[1], v if is_c(m[2], -1) else C(0), v if is_c(m[3], -1) else C(0))); break
                else:
                    put(('and2', x, y) if boolean(x) and boolean(y) and not self.has_calls(y) else ('and', x, y))
            elif op == 'or' and boolean(x) and boolean(y) and not self.has_calls(y): put(('or2', x, y))
            else: put((op, x, y))
        elif op == 'andc': put(('and', R(a[1]), ('not', R(a[2]))))
        elif op == 'clrlwi': put(narrow(R(a[1]), 32 - int(a[2])))
        elif op == 'rlwinm':
            x, sh, mb, me = R(a[1]), int(a[2]), int(a[3]), int(a[4])
            put(self.rotate(x, sh, mb, me))
        elif op in ('slw', 'srw', 'sraw'): put(({'slw': 'shl', 'srw': 'shr', 'sraw': 'sar'}[op], R(a[1]), R(a[2])))
        elif op == 'rlwimi':
            x, y, sh, mask = R(a[1]), R(a[0]), int(a[2]), self.mask(int(a[3]), int(a[4]))
            put(('or', self.rotate(x, sh, int(a[3]), int(a[4])), C(y[1] & ~mask) if y[0] == 'c' else ('and', y, C(~mask))))
        elif op == 'srawi':
            x = R(a[1]); put(C(signed(x[1]) >> int(a[2])) if x[0] == 'c' else ('sar', x, C(int(a[2])))); state.regs['ca'] = ('sarcarry', x, int(a[2]))
        elif op == 'addze':
            carry = state.regs.get('ca')
            if carry and carry[0] == 'sarcarry' and R(a[1]) == ('shr64', carry[1], C(carry[2])): put(('op64', '/', carry[1], c64(1 << carry[2])))
            elif carry and carry[0] == 'sarcarry' and R(a[1]) == ('op64', '>>', carry[1], C(carry[2])): put(('op64', '/', carry[1], c64(1 << carry[2])))
            elif carry and carry[0] == 'sarcarry' and self.origin(R(a[1])) == self.origin(('sar', carry[1], C(carry[2]))): put(('sdiv', carry[1], C(1 << carry[2])))
            elif carry and carry[0] == 'subfc' and R(a[1]) in (('shr', ('not', ('xor', carry[1], carry[2])), C(31)), ('shr', ('not', ('xor', carry[2], carry[1])), C(31))):
                put(('lowbit', ('cmp', '>', 's', carry[1], carry[2])))          # same sign, and the carry of the difference: only the lowest bit is used
            else: put(add(R(a[1]), self.carried(state, i)))
        elif op == 'adde': put(add(add(R(a[1]), R(a[2])), self.carried(state, i)))
        elif op == 'rotlw': put(self.turned(R(a[1]), R(a[2])))
        elif op == 'extsb': put(('s8', R(a[1])))
        elif op == 'extsh': put(('s16', R(a[1])) if not (R(a[1])[0] == 'ld' and R(a[1])[1] == 's16') else R(a[1]))
        elif op == 'extsw': put(('s64', R(a[1])))
        elif op == 'clrldi' and int(a[2]) >= 32 and R(a[1])[0] == 'shr64': put(('u64', ('and', R(a[1]), C((1 << 64 - int(a[2])) - 1)) if int(a[2]) > 32 else R(a[1])))
        elif op == 'clrldi' and a[2] == '32': put(('u64', R(a[1])))
        elif op == 'cntlzw': put(('clz', R(a[1])))
        elif op == 'subfic':
            n, x = int(a[2]), R(a[1])
            put(self.sub(C(n), x)); state.regs['ca'] = compare('<=', 'u', x, C(n)) if n else compare('==', 'u', x, C(0))
        elif op == 'subfe' and a[1] != a[2] and state.regs.get('ca', ('',))[0] == 'subfc':
            y, x = state.regs['ca'][1:]
            top = lambda e: C(e[1] >> 31) if e[0] == 'c' else ('shr', e, C(31))
            if (R(a[1]), R(a[2])) != (top(x), top(y)): put(add(self.sub(R(a[2]), R(a[1])), add(self.carried(state, i), C(-1))))
            else: put(select(('cmp', '<', 's', x, y), C(-1), C(0)))
        elif op == 'subfe' and a[1] == a[2] and state.regs['ca'][0] == 'subfc':
            _, x, y = state.regs['ca']; put(select(compare('>=', 'u', y, x), C(0), C(-1)))
        elif op == 'addc':
            x, y = R(a[1]), R(a[2])
            put(add(x, y))
            top = lambda e: C(e[1] ^ 0x80000000) if e[0] == 'c' else e[1] if e[0] == 'xor' and is_c(e[2], 0x80000000) else None
            for p, q in ((x, y), (y, x)):                    # a - b + (b ^ the highest bit) carries when a < b
                b = top(q)
                if b is None: continue
                if p[0] == 'sub' and p[2] == b: state.regs['ca'] = compare('<', 's', p[1], b); break
                if b[0] == 'c' and p[0] == 'add' and p[2] == C(-b[1]): state.regs['ca'] = compare('<', 's', p[1], b); break
            else: state.regs['ca'] = ('cmp', '<', 'u', state.regs[a[0]], y)
        elif op == 'subfze' and is_c(R(a[1]), -1) and boolean(state.regs.get('ca', ('',))): put(state.regs['ca'])
        elif op == 'subfze' and is_c(R(a[1]), -1) and state.regs.get('ca', ('',))[0] == 'subfc':
            _, x, y = state.regs['ca']; put(compare('>=', 'u', y, x))
        elif op == 'addme' and R(a[1])[0] == 'shr' and state.regs.get('ca') == compare('==', 'u', R(a[1])[1], C(0)) and is_c(R(a[1])[2], 31):
            put(select(('cmp', '>', 's', R(a[1])[1], C(0)), C(-1), C(0)))
        elif op == 'addme': put(add(add(R(a[1]), self.carried(state, i)), C(-1)))
        elif op == 'subfze': put(add(('not', R(a[1])), self.carried(state, i)))
        elif op == 'mulhwu': put(('mulhighu', R(a[1]), R(a[2])))
        elif op == 'subfe' and a[1] == a[2]:
            put(select(state.regs['ca'], C(0), C(-1)))
        elif op == 'addic':
            x, n = R(a[1]), int(a[2])
            put(add(x, C(n))); state.regs['ca'] = compare('!=', 'u', x, C(0)) if n == -1 else ('carry', x, C(n))
        elif op == 'subfe':
            # addic r,x,-1; subfe r,r,x: x != 0
            carry, x, y = state.regs['ca'], R(a[2]), R(a[1])
            if y == add(x, C(-1)) and carry == compare('!=', 'u', x, C(0)): put(carry)
            elif self.origin(y) == self.origin(add(x, C(-1))) and self.origin(carry) == self.origin(compare('!=', 'u', x, C(0))): put(compare('!=', 'u', x, C(0)))
            else: put(add(self.sub(x, y), add(self.carried(state, i), C(-1))))
        elif op in ('cmpwi', 'cmplwi', 'cmpw', 'cmplw', 'cmpld', 'cmpldi', 'cmpd', 'cmpdi'):
            field = a[0] if a[0].startswith('cr') else 'cr0'
            x, y = a[-2:]
            kind = 'u' if 'l' in op[3:5] else 's'
            x, y = R(x), C(int(y)) if op.endswith('i') else R(y)
            if op in ('cmpwi', 'cmplwi', 'cmpw', 'cmplw'): x, y = [self.low(e) if wide(e) else e for e in (x, y)]          # only the low halves count
            for e in (x, y):
                if op in ('cmpld', 'cmpldi', 'cmpd', 'cmpdi') and e[0] in ('var', 'call'): e[1].compared_whole = True
            state.regs[field] = ('compared', kind, x, y); return
        elif op == 'fcmpu':
            field = a[0] if a[0].startswith('cr') else 'cr0'
            state.regs[field] = ('compared', 'f', R(a[-2]), R(a[-1])); return
        elif op == 'mtctr': put(R(a[0]), 'ctr'); return
        elif op == 'fmr': put(R(a[1]))
        elif op in ('fadd', 'fsub', 'fmul', 'fdiv'): put(('fop', {'a': '+', 's': '-', 'm': '*', 'd': '/'}[op[1]], R(a[1]), R(a[2])))
        elif op in ('fadds', 'fsubs', 'fmuls', 'fdivs'): put(('single', ('fop', {'a': '+', 's': '-', 'm': '*', 'd': '/'}[op[1]], R(a[1]), R(a[2]))))
        elif op in ('fmadd', 'fmsub', 'fnmsub', 'fnmadd', 'fmadds', 'fmsubs', 'fnmsubs', 'fnmadds'):
            single = op.endswith('s')
            e = ('fma', op.rstrip('s') if single else op, R(a[1]), R(a[2]), R(a[3]))
            put(('single', e) if single else e)
        elif op == 'fsel': put(('sel', ('cmp', '>=', 'f', R(a[1]), ('fc', 0.0, 'f64')), R(a[2]), R(a[3])))
        elif op == 'frsp': put(('single', R(a[1])))
        elif op == 'fnabs': put(('fneg', ('fabs', R(a[1]))))
        elif op == 'fneg': put(('fneg', R(a[1])))
        elif op == 'fabs': put(('fabs', R(a[1])))
        elif op == 'fctidz': put(('fctid', R(a[1])))
        elif op == 'fctiwz': put(('fctiw', R(a[1])))
        elif op == 'fcfid':
            x = R(a[1])
            if x[0] == 'bits' and wide(x[1]): put(('i2d', 'wide', x[1])); return
            if x[0] == 'bits' and (x[1][0] in ('u8', 'u16', 'and', 'shr', 'ld') or x[1][0] == 'var' and not x[1][1].wide and not x[1][1].floating): put(('i2d', 'u64', x[1])); return
            if x[0] == 'bits' and x[1][0] in ('c', 's16', 's8'): put(('i2d', 's64', x[1])); return
            if x[0] == 'fctid': put(('i2d', 'wide', ('d2l', x[1]))); return
            if x[0] == 'ld' and x[1] == 'f64': put(('i2d', 'wide', ('ld', 'u64', x[2]))); return
            if x[0] != 'bits' and self.floating(x): put(('i2d', 'wide', ('bits64', x))); return
            if x[0] != 'bits' or x[1][0] not in ('s64', 'u64'): raise Unsupported('a conversion from an unknown number')
            put(('i2d', x[1][0], x[1][1]))
        elif op in ('vwadd', 'vwsub', 'vwmul', 'vwdiv', 'vwsqrt', 'vweq', 'vwint'):          # numbers of a vector (vectors.py): words that hold their bits
            number = lambda e: e[1] if e[0] == 'bitsi' else ('fc', struct.unpack('>f', struct.pack('>I', e[1] & MASK))[0], 'f32') if e[0] == 'c' else ('ld', 'f32', *e[2:]) if e[0] == 'ld' and e[1] == 'u32' else ('bitsf', e)
            x = R(a[1])
            if op == 'vwint': made = ('fop', '*', ('i2d', 's64', x), ('fc', 1.0 / (1 << int(a[2])), 'f32'))
            elif op == 'vwsqrt': made = ('fsqrt', number(x))
            elif op == 'vweq': put(('sel', ('cmp', '==', 'f', number(x), number(R(a[2]))), C(-1), C(0))); return
            else: made = ('fop', {'vwadd': '+', 'vwsub': '-', 'vwmul': '*', 'vwdiv': '/'}[op], number(x), number(R(a[2])))
            put(('bitsi', ('single', made)))
        elif op == 'fsqrts': put(('single', ('fsqrt', R(a[1]))))
        elif op == 'sqrt' or op == 'fsqrt': put(('fsqrt', R(a[1])))
        else: raise Unsupported(i.text)
        if dotted: state.regs['cr0'] = ('compared', 's', state.regs[a[0]], C(0))

    def long_step(self, op, a, R, put):
        """arithmetic on numbers of 64 bits"""
        plain = R
        if op in ('divd', 'mulld') or op in ('add', 'subf', 'and', 'or', 'xor', 'andc') and any(plain(r)[0] == 'op64' for r in a[1:]):
            def R(r): x = plain(r); return ('op64', '>>', x[1], x[2]) if x[0] == 'shr64' else x         # a shift whose result is used whole
        if op in ('add', 'subf', 'and', 'or', 'xor', 'andc'):
            x, y = R(a[1]), R(a[2])
            if not (wide(x) or wide(y) or x[0] == y[0] == 's64') or x[0] in ('shl64',) or y[0] in ('shl64',): return False
            if op == 'subf':
                if wide(x) and wide(y) and 'op64' not in (x[0], y[0]): return False
                q = self.quotient_times(x)
                if q and q[0] == y: put(('op64', '%', y, c64(q[1]))); return True
                put(('op64', '-', y, x)); return True
            if op == 'add':
                for p, sign in ((x, y), (y, x)):               # a division by a constant: the high half of a product, and one more when that is negative
                    if sign == ('op64', '>>u', p, C(63)):
                        s, h = (p[3][1], p[2]) if p[:2] == ('op64', '>>') else (0, p)
                        if h[:2] == ('op64', 'mulhigh') and whole(h[3]): put(('op64', '/', h[2], c64(round((1 << 64 + s) / whole(h[3]))))); return True
                        if h[:2] == ('op64', 'mulhigh') and whole(h[2]): put(('op64', '/', h[3], c64(round((1 << 64 + s) / whole(h[2]))))); return True
                n = whole(y)
                if n is not None and n < 0: put(('op64', '-', x, c64(-n))); return True
                p, q = (x, y) if x[0] == 'op64' and x[1] == '<<' else (y, x)
                if p[:2] == ('op64', '<<') and p[2] == q: put(('op64', '*', q, c64((1 << p[3][1]) + 1))); return True
                put(('op64', '+', x, y)); return True
            if op == 'andc': put(('op64', '&', x, ('op64', '~', y, C(0)))); return True
            put(('op64', {'and': '&', 'or': '|', 'xor': '^'}[op], x, y)); return True
        if op == 'addi' and wide(R(a[1])) and R(a[1])[0] != 'pair':
            n = int(a[2]); put(('op64', '+' if n >= 0 else '-', R(a[1]), c64(abs(n)))); return True
        if op == 'mulld': put(('op64', '*', R(a[1]), R(a[2]))); return True
        if op == 'mulli' and wide(R(a[1])): put(('op64', '*', R(a[1]), c64(int(a[2])))); return True
        if op == 'mulhd': put(('op64', 'mulhigh', R(a[1]), R(a[2]))); return True
        if op == 'divdu': put(('op64', '/u', R(a[1]), R(a[2]))); return True
        if op == 'divd': put(('op64', '/', R(a[1]), R(a[2]))); return True
        if op == 'neg' and wide(R(a[1])): put(('op64', '-', c64(0), R(a[1]))); return True
        if op == 'not' and wide(R(a[1])): put(('op64', '~', R(a[1]), C(0))); return True
        if op in ('sld', 'srd', 'srad'): put(('op64', {'sld': '<<', 'srd': '>>u', 'srad': '>>'}[op], R(a[1]), R(a[2]))); return True
        if op == 'sradi' and R(a[1])[0] in ('op64', 'arg', 'd2l', 'c', 'c64', 'bits64'):
            put(('op64', '>>', R(a[1]), C(int(a[2])))); self.now_regs['ca'] = ('sarcarry', R(a[1]) if a[0] != a[1] else self.now_regs[a[0]][2], int(a[2])); return True
        if op == 'rotldi': put(('op64', '|', ('op64', '<<', R(a[1]), C(int(a[2]))), ('op64', '>>u', R(a[1]), C(64 - int(a[2]))))); return True
        if op == 'rldimi':
            x, y, sh, mb = R(a[1]), R(a[0]), int(a[2]), int(a[3])
            if (sh, mb) == (32, 0): return False
            mask = ((1 << 64 - mb) - 1) & ~((1 << sh) - 1)
            moved = ('op64', '<<', x, C(sh)) if mb == 0 else ('op64', '&', ('op64', '<<', x, C(sh)), c64(mask))
            small = mb == 0 and y[0] == 'u64' and y[1][0] in ('u8', 'u16', 'and') and (y[1][2][1] if y[1][0] == 'and' and is_c(y[1][2]) else {'u8': 255, 'u16': 65535}.get(y[1][0], 1 << 63)) < 1 << sh
            put(('op64', '|', moved, y if small else ('op64', '&', y, c64(~mask)))); return True
        if op == 'sradi' and R(a[1])[0] == 's64': put(('s64', ('sar', R(a[1])[1], C(min(31, int(a[2])))))); return True
        if op == 'sradi': put(('op64', '>>', R(a[1]), C(int(a[2])))); self.now_regs['ca'] = ('sarcarry', R(a[1]), int(a[2])) if a[0] != a[1] else ('unknown',); return True
        if op == 'rldicl':
            x, sh, mb = R(a[1]), int(a[2]), int(a[3])
            if sh == 0: put(('op64', '&', x, c64((1 << 64 - mb) - 1))); return True
            if mb == 64 - sh: put(('op64', '>>u', x, C(mb))); return True
            if mb > 64 - sh: put(('op64', '&', ('op64', '>>u', x, C(64 - sh)), c64((1 << 64 - mb) - 1))); return True
            return False
        if op == 'clrldi':
            x, n = R(a[1]), int(a[2])
            if n == 32 and wide(x) and x[0] != 'shr64': put(('u64', self.low(x))); return True
            if x[0] in ('shr64', 'seedplus', 'seedtimes') or n == 32: return False
            if n > 32 and not wide(x): put(('u64', narrow(x[1] if x[0] in ('s64', 'u64') else x, 64 - n))); return True
            put(('op64', '&', x, c64((1 << 64 - n) - 1))); return True
        if op == 'rldicr':
            x, sh, me = R(a[1]), int(a[2]), int(a[3])
            if sh == 32 and me == 63 or sh == 0: return False if sh else put(('op64', '&', x, c64(((1 << me + 1) - 1) << 63 - me))) or True
            if sh + me == 63 and x[0] in ('op64', 'ld', 'call', 'var', 's64', 'u64') and (wide(x) and x[0] != 'call' or x[0] in ('s64', 'u64')) and not (x[0] in ('s64', 'u64') and x[1][0] == 'shr64'):
                q = whole(x[3]) if x[:2] == ('op64', '*') else None
                put(('op64', '*', x[2], c64(q << sh)) if q else ('op64', '<<', x, C(sh))); return True
            if sh + me == 63 and sh == 32: put(('op64', '<<', x, C(sh))); return True
            if sh + me == 63 and x[0] in ('add', 'sub', 'arg', 'c'): put(('op64', '<<', x, C(sh))); return True
            if sh + me < 63: put(('op64', '&', ('op64', '<<', x, C(sh)), c64(((1 << me + 1) - 1) << 63 - me))); return True
            if sh + me == 63: put(('op64', '<<', x, C(sh))); return True
        return False

    def carried(self, state, i):
        """the carry of the last sum or difference, as 0 or 1"""
        found = self.carry_of(state.regs.get('ca'))
        if found is None: raise Unsupported(i.text)
        return found

    @staticmethod
    def carry_of(carry):
        if carry and boolean(carry): return carry
        if carry and carry[0] == 'subfc': return compare('>=', 'u', carry[2], carry[1])
        if carry and carry[0] == 'carry' and is_c(carry[2]): return compare('>', 'u', carry[1], C(~carry[2][1])) if carry[2] != C(0) else C(0)
        if carry and carry[0] == 'sarcarry' and not wide(carry[1]): return select(compare('<', 's', carry[1], C(0)), compare('!=', 'u', ('and', carry[1], C((1 << carry[2]) - 1)), C(0)), C(0))
        return None

    @staticmethod
    def turned(x, by):
        """the bits of a word moved round by a number of places that is worked out"""
        by = ('and', by, C(31))
        return ('or', ('shl', x, by), ('shr', x, ('and', ('sub', C(32), by), C(31))))

    @staticmethod
    def quotient_times(e):
        """x and n of `x / n * n`"""
        if e[:2] == ('op64', '*') and e[2][:2] == ('op64', '/') and whole(e[3]) and whole(e[2][3]) == whole(e[3]): return e[2][2], whole(e[3])
        return None

    def atomic(self, op, a, state, out, live, put):
        """a word changed in one step, whatever other threads do"""
        R = state.regs.get
        kind = {'atomicadd': 'add', 'atomicaddx': 'add', 'atomicswap': 'swap', 'atomiccompare': 'compare', 'atomiccompare64': 'compare64'}[op]
        args = [R(a[1])] + ([C(int(a[2]))] if op == 'atomicadd' else [R(r) for r in a[2:]])
        if None in args: raise Unsupported(op)
        self.settle(state, out, set(live) | set(self.unread) | {r for r in a[1:] if r[0] == 'r'})
        args = [R(a[1])] + ([C(int(a[2]))] if op == 'atomicadd' else [R(r) for r in a[2:]])
        call = Call('atomic', kind, args); call.loop = self.here(); call.wide = kind == 'compare64'
        out.append(Eval(call)); put(('call', call))

    def refuse(self, text): raise Unsupported(text)

    def has_calls(self, e): return any(x[0] == 'call' for x in walk(e))

    def sub(self, a, b):
        if b[0] == 'c': return add(a, C(-b[1]))
        if a == b: return C(0)
        if a[0] == 'add' and a[2][0] == 'c' and a[1][0] == 'arg': return add(('sub', a[1], b), a[2])          # an object's address, moved by what the object says
        return ('sub', a, b)

    def rotate(self, x, sh, mb, me):
        if x[0] == 'c':
            v = (x[1] << sh | x[1] >> (32 - sh)) & MASK if sh else x[1]
            return C(v & self.mask(mb, me))
        if x[0] == 'clz' and (sh, mb, me) == (27, 31, 31): 
            y = x[1]
            if y[0] == 'sub': return compare('==', 'u', y[1], y[2])
            if y[0] == 'add' and y[2][0] == 'c': return compare('==', 'u', y[1], C(-y[2][1]))
            return compare('==', 'u', y, C(0))
        if x[0] == 'sign' and (sh, mb, me) == (1, 31, 31): return x[1]
        if x[0] == 'and' and (sh, mb, me) == (1, 31, 31):          # -y & ~y is negative only for a positive y
            for a, b in ((x[1], x[2]), (x[2], x[1])):
                if a[0] == 'neg' and b == ('not', a[1]): return compare('>', 's', a[1], C(0))
        mask = self.mask(mb, me)
        if sh and me == 31 - sh and mb == 0: return ('shl', x, C(sh))
        if sh and mb == 32 - sh and me == 31: return ('shr', x, C(32 - sh))
        if x[0] == 'lowbit' and mask == 1 and sh == 0: return x[1]
        if sh == 0: return ('and', x, C(mask))
        left = mask & (MASK << sh) & MASK == mask                       # nothing of what wraps around is kept
        if left: return ('and', ('shl', x, C(sh)), C(mask))
        right = 32 - sh
        if mask & (MASK >> right) == mask: return ('and', ('shr', x, C(right)), C(mask))
        raise Unsupported('a rotation')

    def mask(self, mb, me):
        a, b = MASK >> mb, (MASK << (31 - me)) & MASK
        return a & b if mb <= me else a | b

    # ---- calls
    def arguments(self, takes, state, first='r3', stack={}):
        """the values of a call's arguments, in the order of its signature (stack: place -> value of those that are not in registers)"""
        def half(r):
            x = state.regs.get(r, ('',))
            if x[0] == 'bits' and (self.floating(x[1]) if r[0] == 'r' else wide(x[1])): return False           # all the bits of a number, handed over as they are
            return x[0] in ('fctiw', 'fctid', 'bits')
        if any(half(r) for r in takes if r[0] == 'f'): takes = {r for r in takes if r[0] != 'f'}          # half a conversion is nobody's argument: these numbers are left over
        takes = {r for r in takes if not half(r)}
        for r in sorted(takes):
            if r in state.given and r not in state.regs and r not in self.wanted: raise Forgotten(r)
        while True:                                                    # a callee may seem to look at more than its callers give it
            last = max((r for r in takes if r[0] == 'r'), key=lambda r: int(r[1:]), default=None)
            if last is None or last in state.regs or last in ('r3', 'r4'): break
            takes = set(takes) - {last}
        whole = {int(r[1:]) - 3 for r in takes if r[0] == 'r'}
        floats = sorted((int(r[1:]) for r in takes if r[0] == 'f'))
        if floats: floats = list(range(1, floats[-1] + 1))
        count, out, position = max([*whole, *stack], default=-1) + 1, [], 0
        while position < count or floats:
            if position in stack: out.append(stack[position]); position += 1; continue
            if position >= 8 and not floats: out.append(C(0)); position += 1; continue
            if position in whole: r = f'r{position + 3}'
            elif floats: r = f'f{floats.pop(0)}'
            else: r = f'r{position + 3}'
            if r not in state.regs and r not in takes: out.append(C(0)); position += 1; continue
            if r not in state.regs and r[0] == 'f':                  # the callee looks at more than it is given here: this one and those after it are left out
                floats = []; count = min(count, position); continue
            value = state.regs.get(r, C(0))
            if r[0] == 'f': self.as_number(value)
            out.append(value); position += 1
        return out

    def as_number(self, e):
        """what goes into a floating point register is the number a call gave, not what it left in r3"""
        if e[0] == 'call': e[1].result = 'f1'
        elif e[0] == 'sel': self.as_number(e[2]); self.as_number(e[3])
        elif e[0] == 'var' and not e[1].floating:
            e[1].floating = True
            if e[1].init is not None: self.as_number(e[1].init)
            for arm in getattr(e[1], 'arms', ()): self.as_number(arm.value)

    def as_bits(self, e):
        """a number whose bits went from one kind of register to the other as they are"""
        if e[0] == 'bits' and self.floating(e[1]): return ('bits64', self.as_bits(e[1]))
        if e[0] == 'bits' and wide(e[1]): return ('bitsd', self.as_bits(e[1]))
        if e[0] == 'bits' and e[1][0] == 'call': raise LongResult(e[1][1].site)
        return rebuild(e, self.as_bits)

    def finish_call(self, call, state, out, live, tail):
        for x in [x for e in call.args for x in walk(e)]:
            if x[0] == 'fctiw' or x[0] == 'bits' and not (wide(x[1]) or self.floating(x[1])): raise Unsupported('half a conversion as an argument')
        call.args = [self.as_bits(e) for e in call.args]
        keep = set(live)
        changed = self.machine.changed(call.target) if call.kind == 'direct' else VOLATILE
        if tail and self.returns: keep.add(self.returns)
        self.settle(state, out, {r for r in keep if r not in changed})
        self.now = state
        for o in [o for o in state.stack if self.escaped and o >= self.escaped[0] and o < self.f.frame and not self.untouched(o, call)]: del state.stack[o]
        call.loop = self.here()
        call.site = self.site
        call.wide = call.site in self.long_results and call.site is not None or call.kind in ('direct', 'virtual') and self.types.long(call)
        call.numeric = call.site in self.numbers and not self.types.certain(call)
        out.append(Eval(call))
        for r in list(state.regs):
            if r in changed: del state.regs[r]
        state.given -= set(changed)
        self.unread, self.outgoing = {}, set()
        self.idioms_after_call(call, state, out)
        if tail:
            if self.returns and self.returns not in changed and self.returns in state.regs: out.append(Return(self.as_bits(state.regs[self.returns])))          # the function leaves it alone
            elif self.returns: call.result = self.returns; out.append(Return(('call', call)))
            else: out.append(Return(None))
            return
        for r in ('r3', 'f1'):
            if r in changed: state.regs[r] = ('call', call)
        if 'f1' in changed and self.only_floating(call): self.unread['f1'] = 'result'          # nobody asks for a number only to throw it away: unless it is read, it is for the next call
        if 'f1' in live and 'f1' in changed and not ('r3' in live and 'r3' in changed): call.result = 'f1'
        elif 'f1' in live and 'f1' in changed and call.kind == 'direct' and self.machine.gives.get(call.target) == {'f1'}: call.result = 'f1'
        elif 'f1' in live and 'f1' in changed and call.kind == 'virtual' and self.gives_no_number(call): del state.regs['f1']
        elif 'f1' in live and 'f1' in changed: call.result = 'f1'; del state.regs['r3']          # what is left in r3 is nobody's: whoever reads it is refused

    def gives_no_number(self, call):
        """do all known versions of a virtual method end without having touched f1, and with something of their own in r3?"""
        versions = [v for v in self.types.implementations(call.owner, call.slot) if v in self.machine.lines] if call.owner else []
        def plain(v): return not any(re.match(r'bl? 0x|bctr', l) or re.match(r'(l|f)\w+ f1(,|$)', l) and not l.startswith('fcmp') for l in self.machine.lines[v]) and any(re.match(r'\w+ r3,', l) and not l.startswith(('st', 'cmp')) for l in self.machine.lines[v])
        return bool(versions) and any(plain(v) for v in versions) and not any(self.leaves_number(v) for v in versions)

    def only_floating(self, call):
        """does a call give a floating point number and nothing else?"""
        if call.kind == 'direct': versions = [call.target]
        elif call.kind == 'virtual' and call.owner: versions = [v for v in self.types.implementations(call.owner, call.slot) if v in self.machine.lines]
        else: return False
        return bool(versions) and all(self.leaves_number(v) for v in versions)

    def leaves_number(self, address):
        """does the code of a function put a number in f1 for its caller? (Whether any caller was seen to read it does not say: it may be passed on.)"""
        if address in (RELEASE, DELETE): return False
        lines, gives = self.machine.lines.get(address, ()), self.machine.gives.get(address)
        if not hasattr(self.machine, 'looked_at'): self.machine.looked_at = results.survey(self.machine)
        if set(self.machine.looked_at.get(address, ())) == {'f1'}: return True          # its other callers look at the number and never at r3
        writes = any(re.match(r'(l|f)\w+ f1(,|$)', l) and not l.startswith('fcmp') for l in lines)
        called = [int(l.split()[-1][2:], 16) for l in lines if re.match(r'bl? 0x', l)]
        if gives == {'f1'}: return writes or not called and lines[-1] == 'bctr' or bool(called) and called[-1] != address and self.leaves_number(called[-1])
        return not gives and writes and not called and lines[-1] == 'blr' and not any(re.match(r'\w+ r3,', l) and not l.startswith(('st', 'cmp')) for l in lines)


    def untouched(self, offset, call):
        if self.now.stack[offset][1][0] not in ('s64', 'u64', 'fctiw', 'fctid'): return False
        given = [x[1] for a in call.args for x in walk(a) if x[0] == 'sp' and x[1] <= offset]
        return not given or any(max(given) < e <= offset for e in self.escaped)          # a number between the two kinds of register

    def direct(self, target, state, out, live, tail=False):
        if not self.raw: return self.direct_call(target, state, out, live, tail)
        kept = self.outgoing_words(state)
        try: return self.direct_call(target, state, out, live, tail)
        finally:
            for o in kept: state.stack.pop(o, None)

    def outgoing_words(self, state):
        """what the frame holds where a call's ninth and later arguments go"""
        base = state.regs['r1'][1] + 0x50
        kept = [o for o in self.sizes if base <= o < self.f.frame and o not in state.stack]
        for o in kept: state.stack[o] = (self.sizes[o], ('ld', self.sizes[o], ('sp', o)))
        return kept

    def direct_call(self, target, state, out, live, tail=False):
        if target not in self.machine.takes: raise Unsupported(f'calls {target:08X}, which is not known')
        takes = self.machine.takes[target]
        open_from = self.machine.variadic(target)
        if open_from:
            self.finish_call(Call('direct', target, self.open_arguments(takes, open_from, state, target)), state, out, live, tail); return
        base = state.regs['r1'][1]
        if target == MEMORY_COPY and state.regs.get('r3') == ('sp', base + 0x50) and state.regs.get('r5') == C(POSE_SIZE) and self.poses():
            source = state.regs['r4']; self.pose = C(0) if source == ('sp', self.f.frame + 0x50) and self.f.address in self.poses() else source         # 0: the one this function was given
            for r in ('r4', 'r5'): self.unread.pop(r, None)
            return
        if target == MEMORY_COPY and not self.raw and self.handed_over(state): return
        args = self.posed(takes, state) if target in self.poses() else self.with_stack(takes, state, target)
        self.finish_call(Call('direct', target, args), state, out, live, tail)

    def handed_over(self, state):
        """a structure is copied to where the next call's arguments lie: its words are arguments of that call"""
        to, source, size = (state.regs.get(r, ('',)) for r in ('r3', 'r4', 'r5'))
        first = state.regs['r1'][1] + 0x50
        if to[0] != 'sp' or size[0] != 'c' or not first <= to[1] < first + 8 * 8 or (to[1] - first) % 8 or size[1] % 8: return False
        block = next((b for b in self.f.blocks.values() if self.instruction in b.code), None)
        if block is None: return False
        after = block.code[block.code.index(self.instruction) + 1:]
        call = next((i for i in after if i.op in ('bl', 'bctrl') and not save_helper(i.target or 0)), None)
        if call is None or call.op != 'bl' or call.target not in self.machine.takes or self.stack_count(call.target) <= 8 + (to[1] - first) // 8 and not self.points_at_arguments(call.target): return False
        self.handed_end = to[1] + size[1]
        for o in range(0, size[1], 8): state.stack[to[1] + o] = ('u64', ('ld', 'u64', add(source, C(o))))
        for r in ('r3', 'r4', 'r5'): self.unread.pop(r, None); state.given.discard(r)
        for r in ('r3', 'r4', 'r5'): state.regs.pop(r, None)
        return True

    def open_arguments(self, takes, first, state, target):
        """the arguments of a function that takes any number of them, as many as its format says"""
        args = self.arguments({r for r in takes if r[0] == 'f' or int(r[1:]) < first}, state)
        while len(args) < first - 3: args.append(state.regs.get(f'r{3 + len(args)}', C(0)))
        text = self.origin(state.regs.get(f'r{first - 1}', C(0)))
        count = format_count(text[1], target) if text[0] == 'c' and 0x82000000 <= text[1] < 0x82D00000 else None
        letters = self.origin(state.regs.get(f'r{first}', C(0)))
        if count is None and letters[0] == 'c' and 0x82000000 <= letters[1] < 0x82D00000 and re.fullmatch(r'[a-z]{4,}', text_at(letters[1])):          # a recipe: a letter for each value that follows
            count = 1 + len(text_at(letters[1]))
        if count is None:                      # as many as were set for this call
            count = 0
            while first + count <= 10 and f'r{first + count}' in self.unread: count += 1
        base = state.regs['r1'][1]
        for n in range(first, first + count):
            if n <= 10: value = state.regs.get(f'r{n}')
            else: value = next((state.stack[at][1] for at in (base + 0x50 + 8 * (n - 11) + k for k in (4, 0, 7, 6)) if at in state.stack), None)
            if value is None: raise Unsupported(f'a value for a format that was not found (r{n})')
            args.append(value)
        return args

    def points_at_arguments(self, target):
        """does a function use a structure among its arguments by the address it lies at?"""
        if target in IMPORTS or target in self.poses(): return False
        if target not in self.pointing:
            f = self.machine.function(target)
            self.pointing[target] = any(i.op == 'addi' and i.args[1] == 'r1' and f.frame + 0x10 <= int(i.args[2]) < f.frame + 0x50 + 8 * 16 for b in f.blocks.values() for i in b.code)
        return self.pointing[target]
    pointing, handed_end = {}, None

    def stack_count(self, target):
        """how many arguments the callee takes, when it reads some its caller put on the stack (else 0)"""
        if target in IMPORTS or target in self.poses() or not self.machine.lines.get(target): return 0          # (no code: a function of the console)
        if target not in self.lines_on_stack:
            f = self.machine.function(target)
            places = [i.memory(i.args[-1])[0] - f.frame for b in f.blocks.values() for i in b.code if i.op in self.LOADS and i.args[-1].endswith('(r1)')]
            top = max((p for p in places if 0x50 <= p < 0x50 + 8 * 16), default=None)
            # a number that came in a register and that the callee keeps in its place on the stack is not one the caller puts there
            kept = {i.memory(i.args[-1])[0] - f.frame for b in f.blocks.values() for i in b.code if i.op in ('stfd', 'stfs') and i.args[0] in NUMBER_REGISTERS and i.args[-1].endswith('(r1)')}
            self.places_on_stack[target] = sorted({(p - 0x50) // 8 + 8 for p in places if 0x50 <= p < 0x50 + 8 * 16 and p not in kept})
            self.lines_on_stack[target] = (top - 0x50) // 8 + 9 if top is not None else 0
            for i in (b.code[-1] for b in f.blocks.values() if b.code and f.frame == 0):            # one that only goes on to another leaves them where they are
                if i.op == 'b' and i.target not in f.blocks and i.target in self.machine.lines and i.target != target:
                    self.lines_on_stack[target] = max(self.lines_on_stack[target], self.stack_count(i.target))
                    self.places_on_stack[target] = sorted({*self.places_on_stack[target], *self.places_on_stack.get(i.target, ())})
            self.long_on_stack[target] = {(p - 0x50) // 8 + 8 for b in f.blocks.values() for i in b.code if i.op == 'ld' and i.args[-1].endswith('(r1)') for p in [i.memory(i.args[-1])[0] - f.frame] if 0x50 <= p < 0x50 + 8 * 16}
        return self.lines_on_stack[target]
    whole_vectors = {0x82A1D2F0}               # functions that hand over a structure of floating point numbers: two of them in one register
    lines_on_stack, places_on_stack, long_on_stack = {}, {}, {}          # long: read as 64 bits

    def pairs(self, target):
        """which arguments on the stack are structures of two words"""
        if target in IMPORTS or not self.machine.lines.get(target): return set()
        if target not in self.pairs_on_stack:
            f = self.machine.function(target)
            places = {i.memory(i.args[-1])[0] - f.frame - 0x10 for b in f.blocks.values() for i in b.code if i.op in ('lwz', 'lfs') and i.args[-1].endswith('(r1)')}
            halves = [p // 8 for p in places if 64 <= p < 64 + 8 * 16 and p % 8 == 0]
            self.pairs_on_stack[target] = {p // 8 for p in places if p >= 64 and p // 8 >= min(halves)} if halves else set()
        return self.pairs_on_stack[target]
    pairs_on_stack = {}
    DROPPED = {}                # (function, class, slot) -> registers written before the call that its signature does not name: left over, or the signature is wrong

    def poses(self):
        """the versions of Model::setupAnim: their last parameter is a structure passed by value"""
        if self.types not in self.animated: self.animated[self.types] = frozenset(self.types.implementations('Model', SETUP_ANIM))
        return self.animated[self.types]
    animated = {}

    def posed(self, takes, state):
        if self.pose is None: raise Unsupported('an animation without its parameters')
        pose, self.pose = self.pose, None
        return self.arguments({r for r in takes if r[0] == 'f' or r in ('r3', 'r10')} | {'r3', 'r10'} | {f'f{n}' for n in range(1, 7)}, state) + [('pose', pose)]

    def with_stack(self, takes, state, target, extra=()):
        """all arguments of a call of a known function; a floating point number uses up the place of a whole one, on the stack as well"""
        count = self.stack_count(target)
        if self.handed_end is not None and self.points_at_arguments(target): count = max(count, 8 + (self.handed_end - state.regs['r1'][1] - 0x50) // 8)
        self.handed_end = None
        if self.on_boundary(target):                      # the rest of the structure, as far as it was written for this call
            end = 9
            while state.regs['r1'][1] + 0x50 + 8 * (end - 8) in state.stack: end += 1
            if end > 9: count = max(count, end)
        places = self.places_on_stack[target] if self.stack_count(target) else ()
        values = {i: self.stacked(i, state, target) for i in places}
        if any(v is None for v in values.values()) or not any(r[0] == 'f' for r in takes): return self.on_stack(self.arguments(takes, state), count, state, target)
        return self.arguments(takes, state, stack=values)

    def on_boundary(self, target):
        """is a function given a structure that lies on a boundary of 16 bytes and goes on behind the registers? It keeps the registers 8 bytes further than their own places, so the first place on the stack stays unused"""
        if target in IMPORTS or not self.machine.lines.get(target): return False
        if target not in self.boundaries:
            f = self.machine.function(target)
            self.boundaries[target] = f.frame > 0 and any(i.op == 'std' and i.args[0] == 'r10' and i.args[-1].endswith('(r1)') and i.memory(i.args[-1])[0] - f.frame == 0x50 for b in f.blocks.values() for i in b.code)
        return self.boundaries[target]
    boundaries = {}

    def stacked(self, i, state, target):
        """what stands at the place of argument i, or None"""
        at = state.regs['r1'][1] + 0x50 + 8 * (i - 8)
        if self.f.frame == 0 and not any(at + k in state.stack for k in range(8)): return self.load(state, 'u32', ('sp', at + 4), None)          # what it was given itself
        if i in self.pairs(target):
            size, value = state.stack.get(at, ('', None))
            if size == 'u32':
                if state.stack.get(at + 4, ('',))[0] != 'u32': raise Unsupported('half a structure as an argument')
                value = ('pair', value, state.stack[at + 4][1])
            return value
        return next((state.stack[at + k][1] for k in (4, 7, 6, 0) if at + k in state.stack), None)

    def on_stack(self, args, count, state, target=None):
        """the arguments with those that go on the stack: each has eight bytes, from 80 above the stack pointer on"""
        if count <= 8: return args
        base = state.regs['r1'][1]
        whole = [r for r in range(3, 11)]
        while len(args) < 8:
            r = f'r{3 + len(args)}'
            args.append(state.regs.get(r, C(0)))
        for i in range(max(8, len(args)), count):
            at = base + 0x50 + 8 * (i - 8)
            if target and i in self.pairs(target) and at not in state.stack: break
            if target and i in self.pairs(target):
                size, value = state.stack[at]
                if size == 'u32':
                    if state.stack.get(at + 4, ('',))[0] != 'u32': raise Unsupported('half a structure as an argument')
                    value = ('pair', value, state.stack[at + 4][1])
                args.append(value); continue
            found = next((state.stack[at + k] for k in (4, 7, 6, 0) if at + k in state.stack), None)
            if found is None and self.f.frame == 0 and target: found = 'u32', self.stacked(i, state, target)
            if found is None and i == 8 and target and self.on_boundary(target): args.append(C(0)); continue
            if found is None or found[1][0] == 'arg' and found[1][1][0] in 'rf' and int(found[1][1][1:]) > 13: break          # nothing, or a register that is saved there
            args.append(found[1])
        return args

    def indirect(self, state, out, live, tail=False):
        target = state.regs.get('ctr')
        if target: target = self.origin(target)
        if target and target[0] == 'ld' and target[1] == 'u32' and target[2][0] == 'c' and target[2][1] < 0x821E0000:      # a word of a table in read-only memory
            self.direct(self.types.word(target[2][1]), state, out, live, tail); return
        raw = state.regs.get('ctr')
        choice = self.chosen_slot(state, target)
        table = target[2] if target and target[0] == 'ld' and target[1] == 'u32' else None
        if choice: table = self.choice[2]
        slot, holder = 0, table
        if table is not None and table[0] == 'add' and table[2][0] == 'c': slot, holder = table[2][1], table[1]
        if holder is not None and holder[0] == 'var' and holder[1].init: holder = holder[1].init
        if holder is not None and holder[0] == 'sel' and holder[2][0] == holder[3][0] == 'ld' and holder[2][1] == holder[3][1]: holder = ('ld', holder[2][1], ('sel', holder[1], holder[2][2], holder[3][2]))
        if holder is None or holder[0] != 'ld' or holder[1] != 'u32' or slot % 4: self.through_pointer(raw, state, out, live, tail); return
        object_, slot = holder[2], slot // 4
        first = self.origin(state.regs.get('r3', C(0))) != object_
        if first and self.origin(state.regs.get('r4', C(0))) != object_: self.through_pointer(raw, state, out, live, tail); return
        owner = self.types.object(object_)
        self.site_slot = slot
        written = self.guess(state, first) | {r for r in self.machine.passed.get(self.f.address, ()) if state.regs.get(r) == ('arg', r)}
        handed = self.handed_on(state)
        if len(written | handed | {'r3'}) <= 8: written |= handed                              # more than the registers hold: they are left over
        takes = self.types.virtual(owner, slot, written) if owner else None
        if takes is None: takes = written | self.still_there(written, object_, state)
        elif first: takes = set(takes) | {'r3', 'r4'}
        way = {raw, holder} if raw else {holder}                    # what the call itself was found with
        lost = next((r for r in sorted(takes) if owner and r in state.given and r not in state.regs and r not in self.wanted), None)
        if lost: raise Forgotten(lost)                                # it was read for something else too, and is for the call all the same
        given = [r for r in takes if r in state.regs and (state.regs[r] not in way or r in self.unread)]               # some version of the method may look at more than this caller knows it has
        for kind in 'rf':
            top = max([int(r[1:]) for r in given if r[0] == kind], default=0)
            takes = {r for r in takes if r[0] != kind or int(r[1:]) <= top}
        top = {kind: max([int(r[1:]) for r in set(takes) | {'r3'} if r[0] == kind], default=0) for kind in 'rf'}
        # an argument that the method does not take: the object is not what its name says (a method's own object always is)
        beyond = [r for r in self.unread if r[0] == 'r' and r in written and r in state.regs and int(r[1:]) > top['r']]
        if owner and f"r{top['r'] + 1}" in beyond:
            if self.types.doubt(self.f.address, self.origin(object_)): owner, takes = None, written
            else: takes = set(takes) | {f'r{n}' for n in range(top['r'] + 1, max(int(r[1:]) for r in beyond) + 1)}        # more than it needs does no harm, less does
        if owner: takes = set(takes) | self.written_for_it(takes, written, state)
        needed = set(takes) | {'r3'} | ({'r4'} if first else set())
        args = self.arguments(needed, state)
        count, version = self.types.arity(owner, slot), None
        posed = slot == SETUP_ANIM and self.pose is not None and owner
        if not count and not posed:                                               # as many as the versions of the method read from the stack
            known = [v for v in self.types.implementations(owner, slot) if v in self.machine.takes and v not in IMPORTS]
            version = max(known, key=self.stack_count, default=None)
            if version is not None: count = self.stack_count(version)
            elif len(args) >= 8:                                     # nothing is known of the object: what was put there for this call
                base, count = state.regs['r1'][1], 8
                while any(base + 0x50 + 8 * (count - 8) + k in self.outgoing for k in (0, 4, 6, 7)): count += 1
        args = self.posed(needed, state) if posed else self.with_stack(needed, state, version) if version is not None and self.stack_count(version) else self.on_stack(args, count, state, version)
        given = {'r': len(args) + 2, 'f': sum(self.floating(x) for x in args)}
        more = [r for r in self.unread if r in state.regs and int(r[1:]) > given[r[0]]]
        if more: self.DROPPED[self.f.address, owner, slot] = sorted(more)
        call = Call('virtual', None, args, slot, owner); call.first = first
        if choice: args.insert(1, choice(owner)); call.chosen = True
        self.finish_call(call, state, out, live, tail)

    def written_for_it(self, takes, written, state):
        """what was written for a call although no version of the method known looks at it: one that hands everything on to another method does not show what that is"""
        converted = lambda e: any(x[0] in ('fctiw', 'fctid', 'bits') or x == e and x[0] == 'i2d' or x[0] == 'var' and (x[1].init and converted(x[1].init) or any(converted(a.value) for a in getattr(x[1], 'arms', ()) if a.value != x)) for x in walk(e))              # on its way to or from a whole register, not an argument
        numbers = {r for r in written if r[0] == 'f' and self.unread.get(r) is True and r in state.regs}
        numbers = set() if any(converted(state.regs[r]) for r in numbers) else {r for r in written if r[0] == 'f' and r in state.regs and int(r[1:]) <= max((int(x[1:]) for x in numbers), default=0)}
        top = max([int(r[1:]) for r in takes if r[0] == 'r'], default=3)
        more = [int(r[1:]) for r in written if r[0] == 'r' and r in self.unread and r in state.regs and int(r[1:]) > top]
        between = [r for r in (f'r{n}' for n in range(top + 1, max(more, default=0) + 1)) if r not in self.unread and state.regs.get(r) != ('arg', r)]
        if len(between) > len({r for r in takes if r[0] == 'f'} | numbers): more = []          # a gap that no number accounts for: left over
        return numbers | ({f'r{n}' for n in range(top + 1, max(more) + 1)} - set(between) if more else set())

    def still_there(self, written, object_, state):
        """what a method was given stays in the registers until its first call: when nothing is known of the function called, that may be meant for it. (One argument too many does no harm, one too few does.)"""
        if any(r[0] == 'f' for r in written): return set()
        n, found = max([int(r[1:]) for r in written if r != 'r3'], default=3) + 1, set()
        while f'r{n}' in self.takes and state.regs.get(f'r{n}') == ('arg', f'r{n}') and ('arg', f'r{n}') not in walk(self.origin(object_)):
            found.add(f'r{n}'); n += 1
        return found

    def handed_on(self, state):
        """the numbers a method was given that its own code never looks at: they are for the first one it calls"""
        return {r for r in self.takes if r[0] == 'f' and state.regs.get(r) == ('arg', r) and r in self.machine.untouched(self.f)}

    def through_pointer(self, target, state, out, live, tail):
        """a call of whatever function an address leads to"""
        if target is None: raise Unsupported('a call through nothing known')
        takes = self.guess(state, False) | self.handed_on(state) | ({'r3'} if 'r3' in self.unread or 'r3' in state.regs else set())
        takes |= self.still_there(takes, target, state)
        args = self.arguments(takes, state)
        call = Call('pointer', None, [target] + args)
        self.finish_call(call, state, out, live, tail)

    def chosen_slot(self, state, target):
        """two ways choose different methods and then call at one place: the variable holds the slot"""
        var = state.regs.get('ctr')
        if not target or not (target[0] == 'sel' or target[0] == 'var' and hasattr(target[1], 'arms')): return None
        found, arms = [], []
        def look(e):
            e = self.origin(e)
            if e[0] == 'var' and hasattr(e[1], 'arms'):
                for arm in e[1].arms: look(arm.value); arms.append(arm)
            elif e[0] == 'sel': look(e[2]); look(e[3])
            elif e[0] == 'ld' and e[2][0] == 'add' and e[2][2][0] == 'c': found.append(e)
            else: found.append(None)
        look(target)
        if None in found or any(e[2][1] != found[0][2][1] for e in found): return None
        first = found[0]
        for r, e in state.regs.items():
            if e == target and r != 'ctr': state.regs[r] = C(0)
        def choice(owner):
            def turn(e):
                o = self.origin(e)
                if o[0] == 'var': return o
                return ('sel', o[1], turn(o[2]), turn(o[3])) if o[0] == 'sel' else ('slot', owner, o[2][2][1] // 4)
            made = turn(target)
            for arm in arms:
                if arm.value[0] != 'slot': arm.value = turn(arm.value)
            return made
        self.choice = first
        return choice

    # Calls of unknown objects whose argument was also kept elsewhere, (function, slot) -> registers. Found by the order in which
    # the compiler hands out registers: r11, r10 ... r4 and round again. One out of this order was chosen for the call.
    ALSO_GIVEN = {(0x822CEA40, 16): ('r4',),           # the saved game: how large a buffer has to be
                  (0x82A2C1F8, 4): ('r4',)}
    COMPARED = {}                                          # function -> what Machine.compared_arguments() says
    site_slot = None
    def guess(self, state, first):
        """an argument register that was written and never read again was written for this call"""
        whole = [int(r[1:]) for r in self.unread if r[0] == 'r' and r in state.regs]
        known = next((n for n in range(1, 14) if f'f{n}' not in state.regs and f'f{n}' not in state.given), 14)       # numbers are passed in f1, f2 ... without a gap: one further on is left over
        floats = [n for n in range(1, known) if f'f{n}' in self.unread]
        takes = {f'f{n}' for n in range(1, max(floats, default=0) + 1)}
        if self.f.address not in self.COMPARED: self.COMPARED[self.f.address] = self.machine.compared_arguments(self.f)
        for r in {*self.ALSO_GIVEN.get((self.f.address, self.site_slot), ()), *(() if floats else self.COMPARED[self.f.address].get(self.site_slot, ()))}:
            if r in state.regs: whole.append(int(r[1:]))
            elif r in state.given and r not in self.wanted: raise Forgotten(r)
        top = max(whole, default=3)
        gaps, allowed = 0, len(takes)                          # a floating point argument uses up the place of a whole one
        for n in range(4, top + 1):
            if f'r{n}' in self.unread or n in whole: takes.add(f'r{n}')
            elif gaps < allowed: gaps += 1
            elif f'r{n}' in state.regs or f'r{n}' in state.given: takes.add(f'r{n}')
            else: break                                        # nobody set this one: those after it are left over from something else
        return takes

    # ---- idioms
    def last_calls(self, out, count):
        """the last statements, when they are nothing but this many calls"""
        tail = out[-count:]
        return [s.call for s in tail] if len(tail) == count and all(isinstance(s, Eval) for s in tail) else None

    def read_property(self, size, address, out):
        """boxed = state->getValue(property); boxed = boxed->is(type) ? boxed : null; the value is at +8"""
        if self.raw or address[0] != 'add' or not is_c(address[2], 8) or address[1][0] != 'sel': return None
        _, c, x, y = address[1]
        if is_c(x, 0): c, x, y = negate(c), y, x
        if not is_c(y, 0) or c[0] != 'call' or x[0] != 'call': return None
        calls = self.last_calls(out, 2)
        if not calls or calls[0] is not x[1] or calls[1] is not c[1]: return None
        get, check = calls
        if get.kind != 'virtual' or get.slot != GET_VALUE or len(get.args) != 2 or check.kind != 'virtual' or check.slot != IS_TYPE or check.args[1][0] != 'c': return None
        kind = self.types.kinds().get(check.args[1][1])
        if not kind: return None
        del out[-2:]
        call = Call('get', kind, get.args); call.loop = self.here(); call.boolean = kind == 'Bool'
        out.append(Eval(call))
        return ('call', call)

    def idioms_after_call(self, call, state, out):
        if call.kind == 'direct' and call.target == UNBOX and call.args[0][0] == 'sp':
            at, found = call.args[0][1], {}
            tail = []
            for s in reversed(out[:-1]):
                tail.append(s)
                if isinstance(s, Eval) and s.call.kind == 'direct' and s.call.target == BOX and s.call.args[0] == call.args[0]: break
                if len(tail) > 5: return
            else: return
            box, middle = tail[-1].call, tail[:-1]
            kind = self.types.kinds().get(box.args[1][1]) if box.args[1][0] == 'c' else None
            stores = {s.address[1]: s.value for s in middle if isinstance(s, Store) and s.address[0] == 'sp'}
            sets = [s.call for s in middle if isinstance(s, Eval)]
            others = [s for s in middle if not isinstance(s, (Store, Eval)) and not isinstance(s, Let)]
            if not kind or set(stores) != {at, at + 8} or len(sets) != 1 or others: return
            change = sets[0]
            if change.kind != 'virtual' or change.slot != SET_VALUE or len(change.args) != 3 or change.args[2] != call.args[0]: return
            lets = [s for s in reversed(middle) if isinstance(s, Let)]
            del out[-1 - len(tail):]
            out += lets
            change.kind, change.target, change.args = 'set', kind, [change.args[0], change.args[1], stores[at + 8]]
            change.loop = self.here()
            out.append(Eval(change))
        elif call.kind == 'direct' and call.target == ASSIGN and call.args[0][0] in ('sp', 'arg') and len(call.args) == 3:
            text, literal, length = call.args
            if length[0] != 'call' or length[1].kind != 'direct' or length[1].target != WCSLEN: return
            wanted, picked = {20: C(7), 16: C(0), 0: C(0)}, []
            counted = False
            for s in reversed(out[:-1]):
                if isinstance(s, Eval):
                    if s.call is length[1]: picked.append(s); counted = True; continue
                    if any(x == text for e in s.call.args for x in walk(e)): break
                    continue
                if isinstance(s, (If, Loop, Return)): 
                    continue
                if isinstance(s, Store):
                    for o, v in list(wanted.items()):
                        if s.address == add(text, C(o)) and s.value == v: del wanted[o]; picked.append(s); break
                if not wanted and counted: break
            if wanted or not counted: return
            for s in picked: out.remove(s)
            out[-1] = Eval(Call('text', None, [text, literal])); out[-1].call.loop = self.here()


if __name__ == '__main__':
    import pprint
    machine = Machine()
    ok = collections.Counter()
    for a in sys.argv[1:]:
        t = Translator(machine)
        try: pprint.pprint([vars(s) for s in t.translate(int(a, 16), 'r3' if 'r3' in machine.gives[int(a, 16)] else None)]); ok['ok'] += 1
        except Unsupported as e: print(a, 'UNSUPPORTED', e)
