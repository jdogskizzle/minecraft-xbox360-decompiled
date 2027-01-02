#!/usr/bin/env python3
"""The game's machine code as data: every function's instructions in basic blocks, and which registers a function takes and gives back.

    machine.py ADDRESS      prints what is known of one function

Nothing in the executable says what a function's arguments are, but its code does: a register that is read before it is written
holds an argument, and a call passes on what the callee takes. That is worked out for all functions at once, so that a register
an argument is only passed through in counts too. A result is known from the callers: some of them read it."""
import vectors
import collections, glob, os, pickle, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import WORK

VECTOR_RESULTS = {0x8289F758}          # the determinant of a matrix, in all four words of a vector
CACHE = os.path.join(WORK, 'trace', 'machine.pickle')
SOURCES = os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')
ARGUMENTS = [f'r{n}' for n in range(3, 11)] + [f'f{n}' for n in range(1, 14)]
VOLATILE = {'r0'} | {f'r{n}' for n in range(3, 13)} | {f'f{n}' for n in range(0, 14)} | {'ctr', 'ca'} | {f'cr{n}' for n in (0, 1, 5, 6, 7)}
STORES = {'stw', 'stb', 'sth', 'std', 'stfs', 'stfd', 'stwx', 'stbx', 'sthx', 'stfsx', 'stfdx', 'stfiwx', 'stdx', 'stwu', 'stbu', 'sthu', 'stdu', 'stfsu', 'stfdu', 'stwux', 'stbux', 'sthux', 'stfsux', 'stfdux'}
CONDITIONS = {'beq', 'bne', 'blt', 'bge', 'bgt', 'ble'}


def save_helper(address):
    """the compiler's functions that save ('save') and restore ('restore') the registers a function has to keep"""
    if 0x82B8E63C <= address < 0x82B8E68C: return 'save'
    if 0x82B8E68C <= address < 0x82B8E6E0: return 'restore'
    if 0x82B8F2F0 <= address < 0x82B8F38C: return 'save'
    if 0x82B8F38C <= address < 0x82B8F3E0: return 'restore'
    return None


class Instruction:
    __slots__ = ('op', 'args', 'target', 'reads', 'writes', 'text')

    def __init__(self, text):
        self.text = text
        op, _, rest = text.strip().partition(' ')
        self.op, self.args, self.target = op, [a.strip() for a in rest.split(',')] if rest.strip() else [], None
        if self.args and re.fullmatch(r'0x[0-9a-f]{8}', self.args[-1]) and op.startswith('b'): self.target = int(self.args[-1], 16)
        self.reads, self.writes = self.effects()

    def memory(self, arg):
        """(offset, base register) of `8(r3)`"""
        m = re.fullmatch(r'(-?\d+)\((\w+)\)', arg)
        return (int(m.group(1)), m.group(2)) if m else None

    def effects(self):
        op, args = self.op, self.args
        regs = [r for a in args for r in re.findall(r'\b(?:r\d+|f\d+|cr\d)\b', a)]
        if op in STORES:
            return set(regs), ({args[1]} if op.endswith('ux') else {self.memory(args[-1])[1]} if op.endswith('u') else set())          # with u: the address becomes the new base
        if op.startswith(('cmp', 'fcmp')):
            field = args[0] if args[0].startswith('cr') else 'cr0'
            return {r for r in regs if not r.startswith('cr')}, {field}
        if op in CONDITIONS or op.rstrip('lr') in CONDITIONS and op.endswith('lr'):
            return {next((r for r in regs if r.startswith('cr')), 'cr0')}, set()
        if op == 'mtctr': return set(regs), {'ctr'}
        if op in ('mtlr', 'mflr', 'b', 'bl', 'blr', 'nop', 'twllei', 'twlgei', 'tdllei', 'tdlgei', 'twi', 'dcbt', 'lwsync', 'sync', '.long'): return set(regs) if op == 'mtlr' else set(), {'r12'} if op == 'mflr' else set()
        if op in ('bctr', 'bctrl'): return {'ctr'}, set()
        if op in ('bdnz', 'bdz'): return {'ctr'}, {'ctr'}
        if op in ('bdzf', 'bdnzf'): return {'ctr', 'cr0', 'cr6'}, {'ctr'}
        if not regs: return set(), set()
        reads, writes = {r for r in regs[1:] if not r.startswith('cr')}, {regs[0]}
        if op in ('rlwimi', 'rldimi'): reads.add(regs[0])
        if op in ('adde', 'subfe', 'addze', 'subfze', 'addme', 'subfme'): reads.add('ca')
        if op.rstrip('.') in ('subfic', 'addic', 'subfc', 'addc', 'adde', 'subfe', 'addze', 'subfze', 'srawi', 'sradi', 'sraw'): writes.add('ca')
        if op.endswith('.'): writes.add('cr0')
        if op.startswith('atomic'): return {r for r in regs[1:]}, {regs[0]}
        if op.endswith('u') and op.startswith('l'): writes.add(self.memory(args[-1])[1])
        if op.endswith('ux') and op.startswith('l'): writes.add(args[1])
        if op == 'fsel': pass
        return reads, writes


class Block:
    __slots__ = ('label', 'code', 'next')

    def __init__(self, label): self.label, self.code, self.next = label, [], []


class Function:
    def __init__(self, address, lines):
        self.address, self.blocks, self.order = address, {}, []
        labels = {int(l[2:], 16) for l in lines if l.startswith('L ')}
        self.frame, count = 0, 0
        block = self.start(address)
        for line in lines:
            if line.startswith('L '):
                label = int(line[2:], 16)
                if label in self.blocks: continue
                if block is not None and not self.ended(block): block.next.append(label)
                block = self.start(label)
                continue
            i = Instruction(line)
            if block is None:
                if i.op in ('.long', 'nop'): continue
                count += 1; block = self.start(('dead', count))
            if i.op == 'stwu' and i.args[0] == 'r1': self.frame = -i.memory(i.args[1])[0]
            block.code.append(i)
            conditional = i.op in CONDITIONS or i.op in ('bdnz', 'bdz', 'bdzf', 'bdnzf')
            if conditional:
                count += 1; following = ('after', count)
                if i.target in labels: block.next += [i.target, following]
                else: block.next += [('tail', i.target), following]
                block = self.start(following)
            elif i.op.endswith('lr') and i.op != 'blr' and i.op != 'mflr' and i.op != 'mtlr':
                count += 1; following = ('after', count)
                block.next += ['return', following]; block = self.start(following)
            elif i.op == 'b':
                if i.target in labels or i.target == address: block.next.append(i.target)
                block = None
            elif i.op in ('blr', 'bctr'): block = None
        def past(label):          # a way straight on to the next label
            for _ in range(8):
                b = self.blocks.get(label)
                if b is None or b.code or len(b.next) != 1: break
                label = b.next[0]
            return label
        for b in self.blocks.values():
            after = [past(n) for n in b.next]
            if len(set(after)) == len(b.next): b.next = after

    def start(self, label):
        self.blocks[label] = Block(label); self.order.append(label)
        return self.blocks[label]

    def ended(self, block):
        return bool(block.code) and (block.code[-1].op in ('b', 'blr', 'bctr') or bool(block.next))


# functions of the console's kernel: name, what they take and what they give
IMPORTS = {0x82C0AB9C: ('XNotifyGetNext', 4, True), 0x82C0AA5C: ('KeTlsGetValue', 1, True), 0x82C0AA3C: ('KeTlsSetValue', 2, True), 0x82C0AA4C: ('KeTlsAlloc', 0, True), 0x82C0AA6C: ('RtlLeaveCriticalSection', 1, False),
           0x82C0AA7C: ('RtlEnterCriticalSection', 1, False), 0x82C0AA8C: ('RtlInitializeCriticalSection', 1, False), 0x82C0AA9C: ('RtlInitializeCriticalSectionAndSpinCount', 2, True),
           0x82C0AAAC: ('RtlTryEnterCriticalSection', 1, True), 0x82C0B29C: ('KeGetCurrentProcessType', 0, True), 0x82C0B30C: ('KeSetEvent', 3, True), 0x82C0B3AC: ('ObDereferenceObject', 1, False),
           0x82C0B42C: ('RtlInitAnsiString', 2, False), 0x82C0B4AC: ('NtClose', 1, True), 0x82C0B53C: ('KeQuerySystemTime', 1, False), 0x82C0B2FC: ('KeQueryPerformanceFrequency', 0, True)}
NUMBERS_ONLY = {0x82B908A8, 0x82458350, 0x824582E8, 0x823BA658}      # pow, Mth::cos, Mth::sin and Mth::round: they take no object, though their code looks at r3


class Machine:
    """All functions, with `takes` (registers) and `gives` ('r3' and 'f1')"""

    def __init__(self):
        newest = max(os.path.getmtime(p) for p in glob.glob(SOURCES))
        if os.path.exists(CACHE) and os.path.getmtime(CACHE) > max(newest, os.path.getmtime(__file__)):
            self.lines, self.takes, self.gives, self.passed, self.clobbers, self.last = pickle.load(open(CACHE, 'rb'))
        else:
            self.lines = self.read()
            self.takes, self.gives, self.passed, self.clobbers = {}, {}, {}, {}
            self.solve()
            pickle.dump((self.lines, self.takes, self.gives, self.passed, self.clobbers, self.last), open(CACHE, 'wb'))
        for a, (_, count, gives) in IMPORTS.items(): self.takes[a], self.gives[a] = frozenset(f'r{3 + i}' for i in range(count)), frozenset({'r3'} if gives else ())
        for a in NUMBERS_ONLY:
            self.takes[a] = frozenset(r for r in self.takes.get(a, ()) if r[0] == 'f')
            if 'f1' in self.gives.get(a, ()): self.gives[a] = frozenset({'f1'})
        self.made = {}

    def read(self):
        out = {}
        for path in glob.glob(SOURCES):
            current, cases = None, None
            for line in open(path):
                if line.startswith('PPC_FUNC_IMPL'):
                    m = re.search(r'sub_([0-9A-Fa-f]{8})\)', line)
                    current = int(m.group(1), 16) if m else None
                    if m: out[current] = []
                    continue
                if current is None: continue
                text = line.strip()
                m = re.match(r'switch \(ctx\.(r\d+)\.u(?:32|64)\)', text)
                if m: cases = []; index = m[1]; continue
                if cases is not None:                                  # a jump table: written as the comparisons it stands for
                    if text.startswith('goto loc_'): cases.append(text[9:-1])
                    if text != '}': continue
                    if out[current] and out[current][-1] == 'bctr': out[current].pop()
                    other = collections.Counter(cases).most_common(1)[0][0]
                    for k, label in enumerate(cases):
                        if label != other: out[current] += [f'cmplwi cr7,{index},{k}', f'beq cr7,0x{label.lower()}']
                    out[current].append(f'b 0x{other.lower()}'); cases = None; continue
                if text.startswith('// ') and not text.startswith('// ERROR'): out[current].append(text[3:].strip())
                elif re.match(r'loc_(\w+):', text): out[current].append('L ' + text[4:-1])
                elif line.startswith('}'): current = None
        for lines in out.values(): self.atomic(lines)
        return out

    def atomic(self, lines):
        """a loop that changes a word in one step with no interrupts in between, written as one instruction"""
        i = 0
        while i < len(lines):
            if not lines[i].startswith('mfmsr') or not lines[i - 1].startswith('L '): i += 1; continue
            end = next((j for j in range(i, min(i + 12, len(lines))) if lines[j] == f'bne 0x{lines[i - 1][2:].lower()}'), None)
            body = [l.split(' ', 1) for l in lines[i:end] if not l.startswith(('mfmsr', 'mtmsr'))] if end else []
            if len(body) in (2, 3) and body[0][0] == 'lwarx' and body[-1][0] == 'stwcx.':
                old, _, address = body[0][1].split(',')
                kept = body[-1][1].split(',')[0]
                if len(body) == 2: made = [f'atomicswap {old},{address},{kept}']
                elif body[1][0] == 'addi' and body[1][1].split(',')[1] == old:
                    made = [f'atomicadd {kept},{address},{body[1][1].split(",")[2]}'] + ([f'addi {old},{kept},{-int(body[1][1].split(",")[2])}'] if kept != old else [])
                elif body[1][0] == 'add' and old in body[1][1].split(',')[1:]:
                    other = [r for r in body[1][1].split(',')[1:] if r != old]
                    made = [f'atomicaddx {kept},{address},{other[0]}', f'subf {old},{other[0]},{kept}'] if other and kept != old else None
                else: made = None
                if made: lines[i:end + 1] = made
            elif len(body) == 4 and body[0][0] == 'lwarx' and body[1][0] == 'cmpw' and body[2][0] == 'bne' and body[3][0] == 'stwcx.':
                old, _, address = body[0][1].split(',')
                field, x, y = body[1][1].split(',')
                if x == old:
                    lines[i:end + 1] = [f'atomiccompare {old},{address},{y},{body[3][1].split(",")[0]}', f'cmpw {field},{old},{y}', f'bne {body[2][1]}']
                    for j in range(i, min(i + 9, len(lines))):          # the way out where it was another value writes that one back: nothing changes
                        if lines[j] == f'stwcx. {old},0,{address}':
                            del lines[j:j + 2 if lines[j + 1].startswith('mtmsr') else j + 1]; break
            elif len(body) == 4 and body[0][0] == 'ldarx' and body[1][0] == 'cmpd' and body[2][0] == 'bne' and body[3][0] == 'stdcx.':          # the same for 64 bits
                old, _, address = body[0][1].split(',')
                field, x, y = body[1][1].split(',')
                if x == old:
                    lines[i:end + 1] = [f'atomiccompare64 {old},{address},{y},{body[3][1].split(",")[0]}', f'cmpd {field},{old},{y}', f'bne {body[2][1]}']
                    for j in range(i, min(i + 9, len(lines))):
                        if lines[j] == f'stdcx. {old},0,{address}':
                            del lines[j:j + 2 if lines[j + 1].startswith('mtmsr') else j + 1]; break
            i += 1

    def function(self, address):
        if address not in self.made:
            lines = []
            for line in self.lines[address]:          # a function that hands back a vector has no place for it in C++: its few lines are written here
                called = int(line[3:], 16) if re.fullmatch(r'bl 0x\w{8}', line) else None
                lines += vectors.straight(self.lines[called]) if called in VECTOR_RESULTS else [line]
            self.made[address] = Function(address, vectors.expand(lines))
        return self.made[address]

    def variadic(self, address):
        """the register a function's variable arguments (`...`) start in, as a number, or None: it saves all of them and hands on where they are"""
        if address not in self.open_ended:
            saved, frame, given = [], 0, set()
            for line in self.lines.get(address, ()):
                m = re.fullmatch(r'std r(\d+),(\d+)\(r1\)', line)
                if not frame and m and int(m[2]) == 16 + 8 * (int(m[1]) - 3): saved.append(int(m[1]))
                m = re.fullmatch(r'stwu r1,-(\d+)\(r1\)', line)
                if m: frame = int(m[1])
                m = re.fullmatch(r'addi r\d+,r1,(\d+)', line)
                if m and frame: given.add(int(m[1]) - frame)
            start = next((r for r in saved if 16 + 8 * (r - 3) in given), None)
            read = {int(m[1]) - frame for line in self.lines.get(address, ()) for m in [re.fullmatch(r'l\w+ [rf]\d+,(\d+)\(r1\)', line)] if m}
            whole = start is not None and saved == list(range(saved[0], 11)) and start == saved[0] and not any(16 + 8 * (start - 3) <= p < 80 for p in read)
            self.open_ended[address] = start if whole else None
        return self.open_ended[address]
    open_ended = {}

    def solve(self):
        """repeats the liveness of all functions until nothing new comes out: a callee's arguments make a caller's, a caller's use makes a callee's result"""
        functions = {a: Function(a, l) for a, l in self.lines.items() if l}
        callers = collections.defaultdict(set)
        for a, f in functions.items():
            self.takes[a], self.gives[a] = frozenset(), frozenset()
            for b in f.blocks.values():
                for i in b.code:
                    if i.op in ('bl', 'b') and i.target and i.target != a: callers[i.target].add(a)
        self.outside(functions, callers)
        self.spoil(functions, callers)
        self.last = self.endless(functions)
        self.disprove(functions)
        self.settle(functions, callers, functions)
        # An argument that is only handed on to a virtual method is read by nothing here; that it is one shows in the callers, who
        # give it a value nothing else reads.
        untouched = {a: self.untouched(f) for a, f in functions.items()}
        more = collections.defaultdict(set)
        for f in functions.values():
            for b in f.blocks.values():
                unread = set()
                for i in b.code:
                    if i.op in ('bl', 'b') and i.target in functions and i.target not in f.blocks and not save_helper(i.target):
                        more[i.target] |= (unread & untouched[i.target]) - self.takes[i.target] - self.never[i.target]
                    unread -= i.reads
                    if i.op in ('bl', 'bctrl', 'bctr'): unread = set()
                    else: unread |= {r for r in i.writes if r in ARGUMENTS and r != 'r3'}
        for a in more:                                          # a number in f1 that the function also gives: what the caller has there is its own result
            if more[a] == {'f1'} and 'f1' in self.gives[a]: more[a] = set()
        self.passed = {a: frozenset(r) for a, r in more.items() if r}
        self.settle(functions, callers, self.passed)
        # a function that gives a floating point number and never touches r3 does not take or give an object: what its callers find there is left over
        more = True
        while more:
            more = False
            for a, f in functions.items():
                if self.gives[a] == {'r3', 'f1'} and 'r3' not in self.clobbers[a]: self.gives[a] = frozenset({'f1'})
                if self.gives[a] == {'f1'} and 'r3' in self.takes[a]:
                    takes = self.liveness(f)[0]
                    if 'r3' not in takes: self.takes[a] = takes; more = True

    def outside(self, functions, callers):
        """what the console's own functions take: their code is not in the game, but whoever calls one sets registers for it that nothing else reads"""
        def settings(a):
            """for every call in a function, which places set the argument registers that arrive there, and which of those settings are read by the function itself"""
            f, before, read, calls = functions[a], {}, set(), []
            before[a], waiting = frozenset((r, None) for r in ARGUMENTS), [a]                     # None: as the function was given it
            while waiting:
                label = waiting.pop()
                now, carrier = set(before[label]), None
                for n, i in enumerate(f.blocks[label].code):
                    read |= {s for s in now if s[0] in i.reads}
                    if 'ca' in i.reads and carrier: read |= {s for s in now if s[0] == carrier}           # that difference was only made for its carry
                    if 'ca' in i.writes: carrier = i.args[0] if i.op.rstrip('.') in ('subfic', 'subfc', 'addic', 'addc') and 'ca' not in i.reads else None
                    elif carrier in i.writes: carrier = None
                    if i.op in ('bl', 'b') and i.target not in f.blocks: calls.append((i.target, frozenset(now)))
                    if i.op == 'bl' and not save_helper(i.target or 0) or i.op == 'bctrl': now = set()
                    else: now = {s for s in now if s[0] not in i.writes} | {(r, (label, n)) for r in i.writes if r in ARGUMENTS and r[0] == 'r'}
                for n in f.blocks[label].next:
                    if n in f.blocks and not (n in before and now <= before[n]): before[n] = before.get(n, frozenset()) | now; waiting.append(n)
            return read, calls
        known = {}
        def given(target, seen):
            found = set()
            for a in callers[target] & functions.keys():
                if a not in known: known[a] = settings(a)
                read, calls = known[a]
                arriving = set().union(*(s for t, s in calls if t == target))
                found |= {r for r, where in arriving if where is not None and (r, where) not in read}
                own = {r for r, where in arriving if where is None}
                if own and a not in seen: found |= given(a, seen | {a}) & own       # what the function was given and hands on
            return found
        for t in [t for t in callers if t not in functions and t not in IMPORTS and not save_helper(t)]:
            last = max((int(r[1:]) for r in given(t, {t})), default=2)
            self.takes[t], self.gives[t] = frozenset(f'r{k}' for k in range(3, last + 1)), frozenset({'r3'})
        for t, (_, count, gives) in IMPORTS.items(): self.takes[t], self.gives[t] = frozenset(f'r{3 + i}' for i in range(count)), frozenset({'r3'} if gives else ())

    def spoil(self, functions, callers):
        """which of the registers a call may change each function really changes (the compiler looked, and keeps values in the others)"""
        for a, f in functions.items():
            found = set()
            for b in f.blocks.values():
                for i in b.code:
                    if i.op in ('bctrl', 'bctr'): found |= VOLATILE
                    elif i.op in ('bl', 'b'):
                        if i.target is not None and i.target not in functions and i.target not in f.blocks and not save_helper(i.target): found |= VOLATILE
                    else: found |= i.writes & VOLATILE
            self.clobbers[a] = frozenset(found | {'r0', 'r11', 'r12'})
        waiting = collections.deque(functions)
        while waiting:
            a = waiting.popleft()
            for c in callers[a]:
                if c in functions and not self.clobbers[a] <= self.clobbers[c]: self.clobbers[c] |= self.clobbers[a]; waiting.append(c)

    def endless(self, functions):
        """the functions that never come back: they throw, or call one that does, on every way through"""
        def comes_back(f):
            seen, todo = set(), [f.address]
            while todo:
                label = todo.pop()
                if label in seen or label not in f.blocks: continue
                seen.add(label)
                for i in f.blocks[label].code:
                    if i.op == 'bl' and i.target in found: break
                    if i.op in ('bctr', 'blr') or i.op.endswith('lr') and i.op not in ('mtlr', 'mflr'): return True
                    if i.op == 'b' and i.target not in f.blocks: 
                        if i.target not in found: return True
                        break
                else:
                    for n in f.blocks[label].next:
                        if n == 'return' or isinstance(n, tuple): return True
                        todo.append(n)
            return False
        found, before = set(), None
        while before != len(found):
            before = len(found)
            found |= {a for a, f in functions.items() if a not in found and not comes_back(f)}
        return found

    def disprove(self, functions):
        """a register that some caller does not care to set is no argument, however the function's code looks"""
        self.never = collections.defaultdict(set)
        candidates = frozenset(ARGUMENTS) - {'r3'}
        waiting, queued = collections.deque(functions), set(functions)
        while waiting:
            a = waiting.popleft(); queued.discard(a)
            f = functions[a]
            unset, todo = {a: frozenset(self.never[a])}, [a]
            while todo:
                label = todo.pop()
                now, b, ends = set(unset[label]), f.blocks[label], False
                for i in b.code:
                    if i.op in ('bl', 'b') and i.target in functions and i.target not in f.blocks and not save_helper(i.target):
                        if not now <= self.never[i.target]:
                            self.never[i.target] |= now
                            if i.target not in queued: waiting.append(i.target); queued.add(i.target)
                    if i.op == 'bl' and i.target in self.last: ends = True; break
                    if i.op == 'bl' and not save_helper(i.target or 0): now |= self.changed(i.target) & candidates - {'f1'}
                    elif i.op == 'bctrl': now |= candidates - {'f1'}
                    else: now -= i.writes
                for n in b.next if not ends else ():
                    if n in f.blocks and (n not in unset or not now <= unset[n]): unset[n] = frozenset(now | unset.get(n, frozenset())); todo.append(n)

    def changed(self, target): return self.clobbers.get(target, VOLATILE)

    def untouched(self, f):
        """the argument registers that can still hold what the caller put there when a virtual method is called"""
        found, seen, todo = set(), set(), [(f.address, frozenset(ARGUMENTS) - {'r3'})]
        while todo:
            label, kept = todo.pop()
            if (label, kept) in seen or label not in f.blocks: continue
            seen.add((label, kept))
            for i in f.blocks[label].code:
                if i.op in ('bctrl', 'bctr'): found |= kept; kept = frozenset(); break
                if i.op == 'bl' and not save_helper(i.target or 0): kept = frozenset(); break
                kept -= i.writes
            if kept: todo += [(n, kept) for n in f.blocks[label].next]
        return found

    def compared_arguments(self, f):
        """place in the table -> the argument registers that were filled for a virtual call and compared or stored before it: a
        value that is only for that comparison would not be the one next to the arguments, with nothing in the register after it"""
        sites, seen, todo = {}, {}, [(f.address, (frozenset(), frozenset(), frozenset()))]           # sites: of the last visit, when all ways that lead there are known
        while todo:
            label, now = todo.pop()
            if label not in f.blocks: continue
            if label in seen:
                old = seen[label]
                now = old[0] & now[0], (old[1] | now[1]) & old[0] & now[0], old[2] | now[2]
                if now == old: continue
            seen[label] = now
            filled, looked, written, slots, target = set(now[0]), set(now[1]), set(now[2]), {}, None
            for at, i in enumerate(f.blocks[label].code):
                if i.op in ('bctrl', 'bctr') or i.op == 'bl' and not save_helper(i.target or 0):
                    n = 4
                    while f'r{n}' in filled: n += 1
                    filling = [f'r{k}' for k in range(4, n)]
                    given = f'r{n}' not in written and n <= 10 and looked & set(filling)
                    if i.op == 'bctrl' and target is not None: sites[label, at] = target, filling if given else ()
                    filled, looked, written, slots, target = set(), set(), set(), {}, None; continue
                base = i.op.rstrip('.')
                harmless = base in ('cmpwi', 'cmplwi', 'cmpw', 'cmplw') or base in ('stw', 'stb', 'sth') and not i.args[1].endswith(f'({i.args[0]})') or base == 'mr' and int(i.args[0][1:]) >= 14
                for r in i.reads:
                    if r in filled:
                        if harmless and (base not in ('stw', 'stb', 'sth') or r == i.args[0]): looked.add(r)
                        else: filled.discard(r)
                if base == 'mtctr': target = slots.get(i.args[0])
                for r in i.writes:
                    if re.fullmatch(r'r([4-9]|10)', r): filled.add(r); looked.discard(r); written.add(r)
                    slots.pop(r, None)
                if base == 'lwz':
                    offset, _ = i.memory(i.args[1])
                    if offset % 4 == 0 and offset >= 0: slots[i.args[0]] = offset // 4
            todo += [(n, (frozenset(filled), frozenset(looked), frozenset(written))) for n in f.blocks[label].next]
        found = collections.defaultdict(set)
        for slot, registers in sites.values(): found[slot] |= set(registers)
        return {slot: registers for slot, registers in found.items() if registers}

    def settle(self, functions, callers, first):
        waiting, queued = collections.deque(first), set(first)
        while waiting:
            a = waiting.popleft(); queued.discard(a)
            takes, gives = self.liveness(functions[a], collect=True)[:2]
            if takes != self.takes[a]:
                self.takes[a] = takes
                for c in callers[a]:
                    if c in functions and c not in queued: waiting.append(c); queued.add(c)
            for callee, regs in gives.items():
                if callee in functions and not regs <= self.gives[callee]:
                    self.gives[callee] |= regs
                    if callee not in queued: waiting.append(callee); queued.add(callee)

    def liveness(self, f, collect=False, returns=None):
        """(arguments, {callee: results read}, {block: registers live at its start})"""
        returned = set(self.gives.get(f.address, ())) if returns is None else set(returns)
        if returns is None and 'f1' in returned and 'f1' not in self.liveness(f, returns=returned - {'f1'})[0] and 'f1' in self.liveness(f, returns=returned)[0]:
            if not self.gives_number_itself(f): returned.discard('f1')          # some way through the function leaves f1 alone: a caller that seems to read it only has it left over
        live, gives = {label: set() for label in f.order}, collections.defaultdict(frozenset)
        changed = True
        while changed:
            changed = False
            for label in reversed(f.order):
                b, now = f.blocks[label], set()
                if not b.next: now = set(returned)
                for n in b.next:
                    if n == 'return': now |= returned
                    elif isinstance(n, tuple) and n[0] == 'tail': now |= self.takes.get(n[1], frozenset()) | set()
                    else: now |= live[n]
                for i in reversed(b.code): now = self.before(i, now, f, returned, gives)
                if now != live[label]: live[label] = now; changed = True
        arguments = frozenset(r for r in live[f.address] if r in ARGUMENTS and r not in getattr(self, 'never', {}).get(f.address, ()))
        return arguments, gives, live

    def gives_number_itself(self, f):
        """does a function put a number in f1 that nothing of its own reads? Then it is for the caller, and one it leaves there on another way was given to it: `return known ? own : given`"""
        live = self.liveness(f, returns=())[2]
        for b in f.blocks.values():
            now = set()
            for n in b.next:
                if isinstance(n, tuple): now |= self.takes.get(n[1], frozenset())
                elif n != 'return': now |= live[n]
            for i in reversed(b.code):
                if 'f1' in i.writes and 'f1' not in now and i.op not in ('bl', 'b', 'bctrl', 'bctr'): return True
                now = self.before(i, now, f, set())
        return False

    def before(self, i, now, f, returned, gives=None):
        """the registers live before an instruction, given those live after it"""
        if i.op in ('bl', 'b') and i.target is not None and (i.op == 'bl' or i.target not in f.blocks):
            kind = save_helper(i.target)
            if kind: return now if i.op == 'bl' else set(returned)
            if i.op == 'b': now = set(returned)
            if gives is not None: gives[i.target] |= {r for r in ('r3', 'f1') if r in now}
            return (now - self.changed(i.target)) | self.takes.get(i.target, frozenset())
        if i.op == 'bctrl': return (now - VOLATILE) | {'ctr', 'r3'} | self.passed.get(f.address, frozenset())
        if i.op == 'bctr': return {'ctr', 'r3'} | self.passed.get(f.address, frozenset())
        if i.op == 'blr': return set(returned)
        return (now - i.writes) | i.reads


if __name__ == '__main__':
    machine = Machine()
    for text in sys.argv[1:]:
        a = int(text, 16)
        print(text, 'takes', sorted(machine.takes[a], key=ARGUMENTS.index), 'gives', sorted(machine.gives[a]))
