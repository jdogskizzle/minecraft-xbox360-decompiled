#!/usr/bin/env python3
"""The game's machine code as data: every function's instructions in basic blocks, and which registers a function takes and gives back.

    machine.py ADDRESS      prints what is known of one function

Nothing in the executable says what a function's arguments are, but its code does: a register that is read before it is written
holds an argument, and a call passes on what the callee takes. That is worked out for all functions at once, so that a register
an argument is only passed through in counts too. A result is known from the callers: some of them read it."""
import collections, glob, os, pickle, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import WORK

CACHE = os.path.join(WORK, 'trace', 'machine.pickle')
SOURCES = os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')
ARGUMENTS = [f'r{n}' for n in range(3, 11)] + [f'f{n}' for n in range(1, 14)]
VOLATILE = {'r0'} | {f'r{n}' for n in range(3, 13)} | {f'f{n}' for n in range(0, 14)} | {'ctr', 'ca'} | {f'cr{n}' for n in (0, 1, 5, 6, 7)}
STORES = {'stw', 'stb', 'sth', 'std', 'stfs', 'stfd', 'stwx', 'stbx', 'sthx', 'stfsx', 'stfdx', 'stfiwx', 'stdx', 'stwu', 'stbu', 'sthu', 'stdu', 'stfsu', 'stfdu', 'stwux'}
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
            return set(regs), ({args[1]} if op == 'stwux' else {self.memory(args[-1])[1]} if op.endswith('u') else set())          # with u: the address becomes the new base
        if op.startswith(('cmp', 'fcmp')):
            field = args[0] if args[0].startswith('cr') else 'cr0'
            return {r for r in regs if not r.startswith('cr')}, {field}
        if op in CONDITIONS or op.rstrip('lr') in CONDITIONS and op.endswith('lr'):
            return {next((r for r in regs if r.startswith('cr')), 'cr0')}, set()
        if op == 'mtctr': return set(regs), {'ctr'}
        if op in ('mtlr', 'mflr', 'b', 'bl', 'blr', 'nop', 'twllei', 'twlgei', 'dcbt', 'lwsync', 'sync', '.long'): return set(regs) if op == 'mtlr' else set(), {'r12'} if op == 'mflr' else set()
        if op in ('bctr', 'bctrl'): return {'ctr'}, set()
        if op in ('bdnz', 'bdz'): return {'ctr'}, {'ctr'}
        if op in ('bdzf', 'bdnzf'): return {'ctr', 'cr0', 'cr6'}, {'ctr'}
        if not regs: return set(), set()
        reads, writes = {r for r in regs[1:] if not r.startswith('cr')}, {regs[0]}
        if op in ('rlwimi', 'rldimi'): reads.add(regs[0])
        if op in ('adde', 'subfe', 'addze', 'subfze', 'addme'): reads.add('ca')
        if op.rstrip('.') in ('subfic', 'addic', 'subfc', 'addc', 'adde', 'subfe', 'addze', 'srawi', 'sradi', 'sraw'): writes.add('ca')
        if op.endswith('.'): writes.add('cr0')
        if op.endswith('u') and op.startswith('l'): writes.add(self.memory(args[-1])[1])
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

    def start(self, label):
        self.blocks[label] = Block(label); self.order.append(label)
        return self.blocks[label]

    def ended(self, block):
        return bool(block.code) and (block.code[-1].op in ('b', 'blr', 'bctr') or bool(block.next))


IMPORTS = {0x82C0AA5C: ('r3', 'r3')}            # functions of the console's kernel: what they take and give (KeTlsGetValue)
NUMBERS_ONLY = {0x82B908A8, 0x82458350, 0x823BA658}      # pow, Mth::cos and Mth::round: they take no object, though their code looks at r3


class Machine:
    """All functions, with `takes` (registers) and `gives` ('r3' and 'f1')"""

    def __init__(self):
        newest = max(os.path.getmtime(p) for p in glob.glob(SOURCES))
        if os.path.exists(CACHE) and os.path.getmtime(CACHE) > max(newest, os.path.getmtime(__file__)):
            self.lines, self.takes, self.gives, self.passed, self.clobbers = pickle.load(open(CACHE, 'rb'))
        else:
            self.lines = self.read()
            self.takes, self.gives, self.passed, self.clobbers = {}, {}, {}, {}
            self.solve()
            pickle.dump((self.lines, self.takes, self.gives, self.passed, self.clobbers), open(CACHE, 'wb'))
        for a, (takes, gives) in IMPORTS.items(): self.takes[a], self.gives[a] = frozenset({takes}), frozenset({gives})
        for a in NUMBERS_ONLY: self.takes[a] = frozenset(r for r in self.takes.get(a, ()) if r[0] == 'f')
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
                m = re.match(r'switch \(ctx\.(r\d+)\.u64\)', text)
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
        return out

    def function(self, address):
        if address not in self.made: self.made[address] = Function(address, self.lines[address])
        return self.made[address]

    def solve(self):
        """repeats the liveness of all functions until nothing new comes out: a callee's arguments make a caller's, a caller's use makes a callee's result"""
        functions = {a: Function(a, l) for a, l in self.lines.items() if l}
        callers = collections.defaultdict(set)
        for a, f in functions.items():
            self.takes[a], self.gives[a] = frozenset(), frozenset()
            for b in f.blocks.values():
                for i in b.code:
                    if i.op in ('bl', 'b') and i.target and i.target != a: callers[i.target].add(a)
        self.spoil(functions, callers)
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
        self.passed = {a: frozenset(r) for a, r in more.items() if r}
        self.settle(functions, callers, self.passed)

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
                now, b = set(unset[label]), f.blocks[label]
                for i in b.code:
                    if i.op in ('bl', 'b') and i.target in functions and i.target not in f.blocks and not save_helper(i.target):
                        if not now <= self.never[i.target]:
                            self.never[i.target] |= now
                            if i.target not in queued: waiting.append(i.target); queued.add(i.target)
                    if i.op == 'bl' and not save_helper(i.target or 0): now |= self.changed(i.target) & candidates - {'f1'}
                    elif i.op == 'bctrl': now |= candidates - {'f1'}
                    else: now -= i.writes
                for n in b.next:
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
                if callee in self.gives and not regs <= self.gives[callee]:
                    self.gives[callee] |= regs
                    if callee not in queued: waiting.append(callee); queued.add(callee)

    def liveness(self, f, collect=False, returns=None):
        """(arguments, {callee: results read}, {block: registers live at its start})"""
        returned = set(self.gives.get(f.address, ())) if returns is None else set(returns)
        if returns is None and 'f1' in returned and 'f1' not in self.liveness(f, returns=returned - {'f1'})[0] and 'f1' in self.liveness(f, returns=returned)[0]:
            returned.discard('f1')          # some way through the function leaves f1 alone: a caller that seems to read it only has it left over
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
