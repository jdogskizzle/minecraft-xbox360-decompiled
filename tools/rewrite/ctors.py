#!/usr/bin/env python3
"""Writes the C++ of simple constructors and destructors from their machine code, as a spec for add.py.

    ctors.py <address> <Class> <address> <Class> ... > spec

Most are the call of the base class, stores into the fields and the class's vtable, so following the registers through
the code gives the source. What this does not understand (an allocation, a loop, arithmetic it does not know) it
reports on stderr and leaves out, to be written by hand."""
import os, re, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import args as machine
import asm

FUNCTIONS = machine.game_functions()
NAMES = {}
# the arguments of the other functions they call: (name, result, argument types)
KNOWN = {
    0x8238BAF8: ('setGoalFlags', 'void', ['uint32_t', 'int32_t']),
    0x824F19C8: ('setShared', 'void', ['uint32_t', 'uint32_t', 'uint32_t']),
    0x82B8E638: ('deleteObject', 'void', ['uint32_t']),
    0x82B8E6F0: ('deleteArray', 'void', ['uint32_t']),
    0x824A0940: ('destroyPath', 'void', ['uint32_t']),
    0x82461758: ('letPassDoors', 'void', ['uint32_t', 'bool']),
    0x82299B00: ('resetWeakPointer', 'void', ['uint32_t']),
    0x824A0AF0: ('destroyPathFinder', 'void', ['uint32_t']),
    0x821E65D0: ('freeOpenSet', 'void', ['uint32_t']),
    0x82327210: ('clearList', 'void', ['uint32_t']),
    0x82223410: ('decref', 'void', ['uint32_t']),
    0x82AE5180: ('newObject', 'uint32_t', ['uint32_t']),
    0x824B1C48: ('constructPathFinder', 'uint32_t', ['uint32_t', 'uint32_t']),
    0x8238C850: ('newPathFinder', 'uint32_t', ['uint32_t']),
    0x825CDBB0: ('newTurtlePathFinder', 'uint32_t', ['uint32_t']),
    0x825DA3D8: ('newPermanentVec3', 'uint32_t', ['double', 'double', 'double']),
    0x821F3208: ('initAvoidEntityGoal', 'void', ['uint32_t', 'uint32_t', 'uint32_t', 'float', 'double', 'double']),
    0x82B8F5D0: ('typeOf', 'uint32_t', ['uint32_t']),
    0x82490E50: ('constructNodeEvaluator', 'uint32_t', ['uint32_t']),
    0x82488480: ('destroyMoveThroughVillageGoal', 'void', ['uint32_t']),
    0x822320C8: ('makeEmptyBlockPos', 'void', ['uint32_t']),
}


VTABLES = {0x820032D4: 'goalVtable', 0x82050D88: 'targetSelectorVtable', 0x82050D98: 'distanceComparatorVtable', 0x82C64048: 'defaultPredicateGlobal'}
DATA, group = {}, ''
# a class's further constructors, which need names of their own
ALTERNATIVES = {0x824FE218: 'WithDefaultInterval', 0x824FEA10: 'WithDefaultInterval', 0x82416FA0: 'WithChance', 0x8246A3E8: 'WithDefaults',
                0x8250E8F0: 'WithIntervals', 0x825AE610: 'WithDefaults', 0x823C3F30: 'WithChance', 0x825D52F8: 'WithChance', 0x82240838: 'WithPartners', 0x821F32C0: 'WithDefaultPredicate'}
for line in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'work', 'game', 'headers', 'common', 'GameData.h')):
    space = re.match(r'namespace (?:game::data::)?(\w+) \{', line)
    if space: group = space.group(1)
    m = re.match(r'\s*constexpr uint32_t (\w+) = 0x([0-9A-F]{8});', line)
    if m: DATA[int(m.group(2), 16)] = f'{group}::{m.group(1)}'


class Unknown(Exception): pass


def signed(v): return v - (1 << 32) if v & 0x80000000 else v


class Function:
    """Follows one function; the parameters are what it reads before writing."""
    cache = {}

    @classmethod
    def of(cls, address):
        if address not in cls.cache: cls.cache[address] = cls(address)
        return cls.cache[address]

    def __init__(self, address):
        self.address, self.code = address, [i.strip() for i in FUNCTIONS[address]]
        self.kinds, self.lines, self.constants, self.calls, self.locals = {}, [], {}, {}, {}
        self.frame, self.returns = 0, False
        self.regs = {'r3': 'self'}; self.left = False; self.allocated = 0
        self.out = {}
        self.run(0, len(self.code), 1)
        self.returns = self.regs.get('r3') == 'self'

    # values are C++ expressions; ('const', n) a number, ('vtable', object) what an object's first word holds, ('slot', object, n)
    def get(self, r):
        if r in self.regs: return self.regs[r]
        n = int(r[1:])
        if (r[0] == 'r' and 4 <= n <= 10) or (r[0] == 'f' and 1 <= n <= 6):
            self.kinds.setdefault(r, None)
            self.regs[r] = ('param', r)
            return self.regs[r]
        raise Unknown(f'{r} is not known')

    def text(self, v, kind=None):
        if isinstance(v, tuple):
            if v[0] == 'const':
                n = v[1]
                if n >= 0x82000000 and n < 0x83000000: return self.constant(n)
                return str(signed(n))
            if v[0] == 'param':
                if kind and self.kinds.get(v[1]) in (None, kind) or kind and self.kinds.get(v[1]) == 'bool': self.kinds[v[1]] = kind
                return v[1]
            if v[0] == 'offset': return f'{self.text(v[1])} + 0x{v[2]:X}'
            raise Unknown(f'value {v[0]}')
        return v

    def constant(self, n):
        if n in DATA: return f'data::{DATA[n]}'
        if n in VTABLES: name = VTABLES[n]
        elif self.is_vtable(n): name = 'vtableAddress' if not any(k == 'vtableAddress' and v != n for k, v in self.constants.items()) else 'partVtableAddress'
        else: name = f'data_{n:08X}'
        self.constants[name] = n
        return name

    def is_vtable(self, n): return n < 0x82200000 and (asm.read(n, 'I', 4) or 0) in FUNCTIONS

    def place(self, r, off):
        base = self.get(r)
        if isinstance(base, tuple) and base[0] == 'offset': base, off = base[1], base[2] + off
        base = self.text(base, 'uint32_t')
        return f'{base} + 0x{off:X}' if off > 0 else base

    def local(self, hint, value, kind='uint32_t'):
        name, n = hint, 2
        while name in self.locals: name, n = f'{hint}{n}', n + 1
        self.locals[name] = kind
        self.emit(f'{kind} {name} = {value};')
        return name

    def emit(self, line): self.lines.append('    ' * self.depth + line)

    def run(self, i, end, depth):
        self.depth = depth
        code = self.code
        while i < end:
            ins = code[i]
            op, _, rest = ins.partition(' ')
            a = [x.strip() for x in rest.split(',')] if rest else []
            i += 1
            self.at = i
            if ins == 'mflr r12' or re.match(r'(mtlr|stw|lwz) r12', ins) or re.match(r'(std|ld|stfd|lfd) [rf]\d+,-\d+\(r1\)', ins) or ins.startswith(('addi r1,r1', 'mtctr', 'addi r31,r1')): continue
            m = re.match(r'stwu r1,-(\d+)\(r1\)', ins)
            if m: self.frame = int(m.group(1)); continue
            if op == 'blr' or op == 'b' and machine.is_save_helper(int(a[0], 16)):
                if depth > 1: self.emit('return self;'); self.left = True
                return
            if op == 'mr' or op == 'fmr':
                if a[0] != a[1]: self.regs[a[0]] = self.get(a[1])
            elif op == 'li': self.regs[a[0]] = ('const', int(a[1]) & 0xFFFFFFFF)
            elif op == 'lis': self.regs[a[0]] = ('const', (int(a[1]) << 16) & 0xFFFFFFFF)
            elif op == 'addi':
                base, off = self.get(a[1]), int(a[2])
                if isinstance(base, tuple) and base[0] == 'const': self.regs[a[0]] = ('const', (base[1] + off) & 0xFFFFFFFF)
                elif isinstance(base, tuple) and base[0] == 'offset': self.regs[a[0]] = ('offset', base[1], base[2] + off)
                else:
                    if self.weak_release(i, a): i = self.after; self.depth = depth; continue
                    self.regs[a[0]] = ('offset', base, off)
            elif op in ('fmul', 'fmuls'):
                kind = 'float' if op == 'fmuls' else 'double'; x, y = self.text(self.get(a[1]), kind), self.text(self.get(a[2]), kind)
                self.regs[a[0]] = f'float({x} * {y})' if op == 'fmuls' else f'{x} * {y}'
            elif op in ('lfs', 'lfd', 'lwz', 'lbz', 'ld'):
                off, base = re.match(r'(-?\d+)\((r\d+)\)', a[1]).groups(); off = int(off)
                if base == 'r1':
                    if op != 'lwz' and op != 'lbz' or off < self.frame: raise Unknown(ins)
                    slot = (off - self.frame - 20) // 8
                    r = f's{slot}'
                    self.kinds.setdefault(r, 'bool' if op == 'lbz' else 'uint32_t'); self.regs[a[0]] = ('param', r); continue
                v = self.get(base)
                if isinstance(v, tuple) and v[0] == 'const' and op in ('lfs', 'lfd'):
                    at = (v[1] + off) & 0xFFFFFFFF
                    n = asm.read(at, 'f', 4) if op == 'lfs' else asm.read(at, 'd', 8)
                    self.regs[a[0]] = repr(n); continue
                if isinstance(v, tuple) and v[0] == 'const':
                    if self.is_vtable(v[1]): self.regs[a[0]] = ('slot', 'self', off // 4); continue
                    at = v[1] + off
                    self.regs[a[0]] = self.local('global', f'wordAt({self.constant(at & 0xFFFFFFFF)})'); continue
                if isinstance(v, tuple) and v[0] == 'vtable': self.regs[a[0]] = ('slot', v[1], off // 4); continue
                if op == 'lwz' and off == 0 and i < len(code) and re.match(r'lwz r\d+,\d+\(%s\)' % a[0], next((c for c in code[i:i + 14] if '(' + a[0] + ')' in c or re.match(rf'\w+ {a[0]},', c)), '')):
                    self.regs[a[0]] = ('vtable', self.text(v, 'uint32_t')); continue
                if op != 'lwz': raise Unknown(ins)
                self.regs[a[0]] = self.local('level' if off == 0xF8 else 'held', f'wordAt({self.place(base, off)})')
            elif op in ('stw', 'stb', 'std', 'stfs', 'stfd'):
                off, base = re.match(r'(-?\d+)\((r\d+)\)', a[1]).groups(); off = int(off)
                v = self.get(a[0])
                if base == 'r1':
                    self.out[(off - 20 if op == 'stw' else off - 23) // 8 + 0] = (v, 'bool' if op == 'stb' else 'uint32_t'); continue
                where = self.place(base, off)
                kind = {'stw': 'uint32_t', 'stb': 'bool', 'std': 'uint64_t', 'stfs': 'float', 'stfd': 'double'}[op]
                t = self.text(v, kind)
                if op == 'stw' and where == 'self': t = self.text(v)
                form = {'stw': 'word({}) = {};', 'stb': 'mcx::g_base[{}] = {};', 'std': 'mcx::at<mcx::be<uint64_t>>({}) = {};', 'stfs': 'floatWord({}) = {};', 'stfd': 'doubleAt({}) = {};'}[op]
                if op == 'stfs' and (re.fullmatch(r'-?[\d.e-]+', t)): t += 'f'
                self.emit(form.format(where, t))
            elif op == 'bl':
                target = int(a[0], 16)
                if machine.is_save_helper(target): continue
                self.call(target)
            elif op == 'b':
                target = int(a[0], 16)
                if machine.is_save_helper(target): return
                raise Unknown(ins)
            elif op == 'bctrl':
                slot = next((v for r, v in ((r, self.regs.get(r)) for r in ('r11', 'r10', 'r9', 'r8', 'r7', 'r6', 'r5')) if isinstance(v, tuple) and v[0] == 'slot'), None)
                if not slot: raise Unknown('which virtual function')
                r4 = self.regs.get('r4')
                passes = f', {self.text(r4)}' if r4 is not None and r4 != ('param', 'r4') else ''
                obj = 'this' if slot[1] == 'self' else f'mcx::fromAddress<void>({slot[1]})'
                used = self.uses_result(i)
                call = f'mcx::vcall<{"uint32_t" if used else "void"}>({obj}, {slot[2]}{passes})'
                self.clobber()
                if used: self.regs['r3'] = self.local('result', call)
                else: self.emit(call + ';')
            elif op in ('clrlwi',):
                if a[2] == '24' and isinstance(self.get(a[1]), tuple) and self.get(a[1])[0] == 'param':
                    self.regs[a[0]] = self.get(a[1]); self.kinds[self.get(a[1])[1]] = 'bool'; continue
                v = self.text(self.get(a[1]), 'uint32_t')
                self.regs[a[0]] = f'({v} & 0x{(1 << (32 - int(a[2]))) - 1:X})'
            elif op in ('cmplwi', 'cmpwi'): self.compare = (self.text(self.get(a[1])), a[2])
            elif op == 'cmplw': self.compare = (self.text(self.get(a[1])), self.text(self.get(a[2])))
            elif op == 'beq':
                target = (int(a[-1], 16) - self.address) // 4
                if not i <= target <= end: raise Unknown(ins)
                self.emit(f'if ({self.compare[0]} != {self.compare[1]}) {{')
                before = dict(self.regs)
                mark = len(self.lines)
                self.left = False
                skip = re.fullmatch(r'b 0x([0-9a-f]+)', code[target - 1])
                other = (int(skip.group(1), 16) - self.address) // 4 if skip and not machine.is_save_helper(int(skip.group(1), 16)) else None
                if other is not None and not target <= other <= end: raise Unknown(ins)
                self.run(i, target if other is None else target - 1, depth + 1)
                self.depth = depth
                if self.left: before = dict(before); self.regs = dict(before); self.left = False
                if len(self.lines) == mark: self.lines.pop()
                else: self.emit('}')
                after, tested = self.regs, self.compare[0]
                self.regs = before
                if other is not None:
                    marked = len(self.lines)
                    if self.lines and self.lines[-1].strip() == '}': self.lines[-1] = '    ' * depth + '} else {'; marked = len(self.lines)
                    else: raise Unknown('an else with nothing before it')
                    self.run(target, other, depth + 1); self.depth = depth
                    if len(self.lines) == marked: self.lines[-1] = '    ' * depth + '}'
                    else: self.emit('}')
                    target = other
                # a register that is zero when what was tested is zero holds what was tested either way
                self.regs = {r: v if after.get(r) == v else after[r] for r, v in self.regs.items() if after.get(r) == v or (after.get(r) == tested and v == ('const', 0))}
                i = target
            else: raise Unknown(ins)

    def weak_release(self, i, a):
        """The inlined release of a weak pointer: the count at +8, and the object's own delete when it reaches zero."""
        if a[2] != '8' or not self.code[i].startswith('mfmsr'): return False
        j = i
        while self.code[j] != 'bctrl': j += 1
        self.emit(f'dropWeakCount({self.text(self.get(a[1]))});')
        self.calls['releaseWeak'] = None
        self.clobber()
        self.after = j + 1
        return True

    def uses_result(self, i):
        for ins in self.code[i:]:
            op, _, rest = ins.partition(' ')
            regs = re.findall(r'\br\d+\b', rest)
            if op.startswith('cmp') and 'r3' in regs: return True
            if op.startswith('st') and 'r3' in regs: return True
            if op in ('bl', 'bctrl', 'blr', 'b'): return False
            if 'r3' in regs[1:] and op not in ('stwu',): return True
            if regs[:1] == ['r3']: return False
        return False

    def clobber(self): self.regs = {r: v for r, v in self.regs.items() if not (r[0] == 'r' and (3 <= int(r[1:]) <= 12 or r == 'r0') or r[0] == 'f' and int(r[1:]) <= 13)}

    def call(self, target):
        if target in KNOWN:
            name, result, types = KNOWN[target]
        elif target in NAMES:
            callee = Function.of(target)
            types, name, result = ['uint32_t'] + [t for t, _ in callee.parameters()], ('destroy' if callee.is_destructor else 'construct') + NAMES[target] + ALTERNATIVES.get(target, ''), 'uint32_t' if callee.returns else 'void'
        else: raise Unknown(f'call of {target:08X}')
        passed, floats = [], 0
        for slot, kind in enumerate(types):
            if kind in ('float', 'double'): floats += 1; r = f'f{floats}'
            else: r = f'r{slot + 3}'
            if slot >= 8 and kind not in ('float', 'double'):
                if slot not in self.out: raise Unknown(f'stack argument {slot} of {target:08X}, have {sorted(self.out)}')
                v, _ = self.out[slot]
            elif r in self.regs or r in ('r4', 'r5', 'r6', 'r7', 'r8', 'r9', 'r10', 'f1', 'f2', 'f3'): v = self.get(r)
            else: raise Unknown(r)
            t = self.text(v, kind)
            passed.append(t)
        self.calls[name] = (target, f'{"void" if result == "void" else result}({", ".join(types)})')
        used = self.uses_result(self.at)
        self.clobber()
        # a constructor hands back the object
        if used and result == 'uint32_t' and (passed[0] != 'self' or name in ('newPathFinder', 'newTurtlePathFinder')):
            hint = {'newPermanentVec3': 'position', 'typeOf': 'type', 'newPathFinder': 'pathFinder', 'newTurtlePathFinder': 'pathFinder', 'constructPathFinder': 'pathFinder'}.get(name, 'made')
            self.regs['r3'] = self.local(hint, f'{name}({", ".join(passed)})')
        else:
            self.emit(f'{name}({", ".join(passed)});')
            if used and result == 'uint32_t': self.regs['r3'] = 'self'

    @property
    def is_destructor(self): return 'goalVtable' in self.constants and self.address != 0x8238BAB0 or any(n.startswith(('delete', 'destroy', 'releaseWeak', 'decref')) for n in self.calls)

    def parameters(self):
        """(type, register) for each slot after the object."""
        ints = {int(r[1:]) - 3 for r in self.kinds if r[0] == 'r'}
        stack = {int(r[1:]) for r in self.kinds if r[0] == 's'}
        floats = max([int(r[1:]) for r in self.kinds if r[0] == 'f'] or [0])
        out, slot, f = [], 1, 0
        while slot <= max(ints | stack or {0}) or f < floats:
            if slot in ints: out.append((self.kinds[f'r{slot + 3}'] or 'uint32_t', f'r{slot + 3}'))
            elif slot in stack: out.append((self.kinds[f's{slot}'], f's{slot}'))
            elif f < floats: f += 1; out.append((self.kinds.get(f'f{f}') or 'double', f'f{f}'))
            else: out.append(('uint32_t', None))
            slot += 1
        return out


def fields_of(cls):
    """offset -> name of the fields of a class and its bases that have a name"""
    import layout
    index, found = layout.header_index(), {}
    while cls in index:
        text = open(index[cls]).read()
        for block in re.findall(rf'namespace game::field::{cls} \{{(.*?)\n\}}', text, re.S):
            for name, offset in re.findall(r'constexpr uint32_t (\w+) = (0x[0-9A-F]+);', block):
                if not name.startswith(('unknown_', 'offset_')): found.setdefault(int(offset, 16), name)
        base = re.search(rf'class {cls} : public (\w+)', text)
        cls = base.group(1) if base else ''
    return found


def write(address, cls, deleting):
    f = Function.of(address)
    names, ints, amounts = {}, 0, 0
    stored, fields = {}, fields_of(cls)
    for line in f.lines:
        m = re.fullmatch(r'\s*.*?\(?\[?self \+ (0x[0-9A-F]+)[)\]] = ([rfs]\d+);', line)
        if m and int(m.group(1), 16) in fields: stored.setdefault(m.group(2), fields[int(m.group(1), 16)])
    params = []
    for n, (kind, r) in enumerate(f.parameters()):
        if deleting: name = 'flags'
        elif r is None: params.append(kind); continue
        elif r == 'r4' and kind == 'uint32_t' and cls != 'NodeEvaluator': name = 'mob'
        elif kind in ('float', 'double'): amounts += 1; name = f'amount{amounts}'
        else: ints += 1; name = f'argument{ints}'
        name = stored.get(r, name) if stored.get(r) not in names.values() and not deleting else name
        names[r] = name; params.append(f'{kind} {name}')
    body = '\n'.join(f.lines)
    for r, n in names.items(): body = re.sub(rf'\b{r}\b', n, body)
    if deleting: member, result = 'destroyAndDelete', 'uint32_t'
    elif f.is_destructor: member, result = 'destroy', 'void'
    else: member, result = 'construct' + ALTERNATIVES.get(address, ''), 'uint32_t'
    if result != 'void': body += '\n    return self;'
    # a value held for a while is named for the field it comes from; one used at once needs no name
    for held, offset in re.findall(r'uint32_t (held\d*) = wordAt\(self \+ (0x[0-9A-F]+)\);', body):
        name = fields.get(int(offset, 16))
        if name and name not in names.values() and not re.search(rf'\b{name}\b', body): body = re.sub(rf'\b{held}\b', name, body)
    for local, value in re.findall(r'uint32_t (\w+) = (.*);\n', body):
        if local == 'self' or len(re.findall(rf'\b{local}\b', body)) != 2: continue
        body = re.sub(rf' *uint32_t {local} = {re.escape(value)};\n(?=[^\n]*(?<!= )\b{local}\b|[^\n]* = {local};)([^\n]*)', lambda m: re.sub(rf'\b{local}\b', lambda _: value, m.group(1)), body)
    body = re.sub(r'if \((\w+) != 0\)', r'if (\1)', body)
    body = body.replace('if ((flags & 0x1) != 0) {\n        deleteObject(self);\n    }', 'if (flags & alsoFreeMemory) deleteObject(self);')
    head = []
    if 'alsoFreeMemory' in body: head.append('constexpr uint32_t alsoFreeMemory = 1;')
    for name, c in f.calls.items():
        if c: head.append(f'constexpr mcx::Function<0x{c[0]:08X}, {c[1]}> {name}{{}};')
    unique = {}
    for name, value in f.constants.items():
        if name in ('goalVtable',): head.append(f'constexpr uint32_t goalVtable = 0x{value:08X};'); continue
        new = cls[0].lower() + cls[1:] + 'Vtable' if name == 'vtableAddress' else cls[0].lower() + cls[1:] + 'PartVtable' if name == 'partVtableAddress' else name
        head.append(f'constexpr uint32_t {new} = 0x{value:08X};')
        if new != name: body = re.sub(rf'\b{name}\b', new, body)
    include = ''
    if 'releaseWeak' in f.calls:
        include = '\n#include "common/WeakCount.h"'
    print(f'@@ {cls}\n== members\n    {result} {member}({", ".join(params)});   // address {address:08X}\n== body\n#include "common/Memory.h"{include}\nnamespace {{')
    print('\n'.join(head))
    print(f'}}\n{result} {cls}::{member}({", ".join(params)}) {{\n    uint32_t self = mcx::toAddress(this);\n{body}\n}}\n')


def main():
    pairs = [(int(a, 16), c, d == 'deleting') for a, c, d in (x.split(':') for x in sys.argv[1:])]
    for a, c, _ in pairs: NAMES[a] = c
    for a, n in asm.symbols()[0].items(): pass
    for a, c, deleting in pairs:
        if '-' == c: continue
        try: write(a, c, deleting)
        except (Unknown, RecursionError, StopIteration, KeyError) as e: print(f'{a:08X} {c}: {type(e).__name__} {e}', file=sys.stderr)


if __name__ == '__main__':
    main()
