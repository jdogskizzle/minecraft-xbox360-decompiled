#!/usr/bin/env python3
"""Drafts the C++ for a mob's registerGoals from its machine code.

    goals.py <Class> [<Class> ...]            e.g. goals.py Cow Pig

registerGoals is a run of `selector.addGoal(priority, new SomeGoal(args))`. This follows the instructions
(straight-line, ignoring the null checks after allocation), keeps track of which register holds what
(this, a constant, a global, a field address, a struct built on the stack), and prints the C++ it comes to,
then the facts the goal classes need declaring: size of the object and the address of its constructor.
Arguments it cannot explain are printed as ??? : read asm.py for those. The harness checks the result."""
import os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import ROOT, WORK, functions
sys.path.insert(0, HERE)
import asm


def main():
    names, _ = asm.symbols()
    ctor_names = {}
    for name, address, _ in functions():
        ctor_names[int(address, 16)] = name
    for target in sys.argv[1:]:
        if re.fullmatch(r'[0-9A-Fa-f]{8}', target): address = int(target, 16)
        else:
            found = [a for a, n in ctor_names.items() if n == f'{target}::registerGoals']
            if len(found) != 1: sys.exit(f'{target}::registerGoals: {len(found)} functions with that name')
            address = found[0]
        draft(target, address, names, ctor_names)


def const(v): return ('c', v & 0xFFFFFFFF)


def label(a, names, ctor):
    return names.get(a) or ctor.get(a) or f'0x{a:08X}'


def draft(cls, entry, names, ctor):
    body = asm.source(entry)
    reg, freg, stack = {'r3': ('this',)}, {}, {}
    pending_new = None
    last_ctor = None
    goals = []                                   # (priority, expression, goal class)
    facts = {}                                   # goal class -> (size, ctor address, parameter types)
    statics = []
    set_since_call = set()
    fset_since_call = set()
    for m in re.finditer(r'^\t// (.*)$', body, re.M):
        ins = m.group(1).strip()
        op, _, rest = ins.partition(' ')
        a = [x.strip() for x in rest.split(',')] if rest else []
        def r(x): return reg.get(x, ('?',))
        if op == 'mr' and a[0].startswith('r'):
            # the other path of the null check after allocation (`mr r5,r28` with r28 = 0): not part of the goal
            if r(a[0])[0] == 'ctor' and r(a[1]) == const(0): continue
            reg[a[0]] = r(a[1]); set_since_call.add(a[0])
        elif op == 'fmr':
            freg[a[0]] = freg.get(a[1], ('?',)); fset_since_call.add(a[0])
        elif op == 'li':
            if r(a[0])[0] == 'ctor' and int(a[1]) == 0: continue       # the null path of the allocation check
            reg[a[0]] = const(int(a[1])); set_since_call.add(a[0])
        elif op == 'lis':
            reg[a[0]] = const(int(a[1]) << 16); set_since_call.add(a[0])
        elif op == 'addi':
            base, off = r(a[1]), int(a[2])
            if a[1] == 'r1': reg[a[0]] = ('stack', off)
            elif base[0] == 'c': reg[a[0]] = ('addr', (base[1] + off) & 0xFFFFFFFF)
            elif base[0] == 'this': reg[a[0]] = ('field', off)
            else: reg[a[0]] = ('?',)
            set_since_call.add(a[0])
        elif op in ('lfd', 'lfs'):
            m2 = re.match(r'(-?\d+)\((r\d+)\)', a[1]); off, base = int(m2.group(1)), r(m2.group(2))
            if base[0] == 'c':
                addr = (base[1] + off) & 0xFFFFFFFF
                v = asm.read(addr, 'Q' if op == 'lfd' else 'I', 8 if op == 'lfd' else 4) or 0
                val = struct.unpack('>d', struct.pack('>Q', v))[0] if op == 'lfd' else struct.unpack('>f', struct.pack('>I', v))[0]
                freg[a[0]] = ('f', val, 'double' if op == 'lfd' else 'float')
            else: freg[a[0]] = ('?',)
            fset_since_call.add(a[0])
        elif op in ('lwz', 'ld'):
            m2 = re.match(r'(-?\d+)\((r\d+)\)', a[1]); off, base = int(m2.group(1)), r(m2.group(2))
            if base[0] == 'c':
                addr = (base[1] + off) & 0xFFFFFFFF
                reg[a[0]] = ('global', addr) if op == 'lwz' else ('struct', addr)
            elif (base[0] == 'stack' or m2.group(2) == 'r1') and op == 'ld':
                if m2.group(2) == 'r1': base = ('stack', 0)
                o = base[1] + off
                reg[a[0]] = ('stackstruct', stack.get(o, ('?',)), stack.get(o + 4, ('?',)))
            else: reg[a[0]] = ('?',)
            set_since_call.add(a[0])
        elif op == 'stw':
            m2 = re.match(r'(-?\d+)\((r\d+)\)', a[1]); off, base = int(m2.group(1)), m2.group(2)
            if base == 'r1': stack[off] = r(a[0])
            elif r(base)[0] == 'c' and r(a[0])[0] != 'c':
                statics.append((r(base)[1] + off) & 0xFFFFFFFF)
        elif op == 'bl' and 0x82B8E640 <= int(a[0], 16) <= 0x82B8F400:
            continue                                    # the compiler's register save and restore helpers, not a call
        elif op == 'bl':
            target = int(a[0], 16)
            name = names.get(target) or ctor.get(target) or ''
            if name == 'operator_new':
                pending_new = r('r3')[1] if r('r3')[0] == 'c' else None
            elif name == 'GoalSelector::addGoal':
                sel = r('r3')
                which = 'goalSelector' if sel == ('field', 0x614) else f'selector_at_0x{sel[1]:X}' if sel[0] == 'field' else 'selector???'
                if last_ctor and r('r5')[0] == 'ctor':
                    goals.append((r('r4')[1] if r('r4')[0] == 'c' else '???', r('r5')[1], which))
                else: goals.append((r('r4')[1] if r('r4')[0] == 'c' else '???', '/* not a plain goal */', which))
            else:
                if pending_new is not None:
                    # a constructor: r3 is the memory, r4.. are the arguments
                    args, types = [], []
                    floats = [f for f in ('f1', 'f2', 'f3', 'f4') if f in fset_since_call]
                    fi = 0
                    top = max((int(k[1:]) for k in set_since_call if k[0] == 'r' and 4 <= int(k[1:]) <= 10), default=3)
                    for k in range(4, top + 1):
                        rk = f'r{k}'
                        v = reg.get(rk) if rk in set_since_call else None
                        if v is not None: args.append(show(v, names, ctor)); types.append(kind(v))
                        elif fi < len(floats):
                            f = freg[floats[fi]]; fi += 1
                            args.append(show(f, names, ctor)); types.append(f[2] if f[0] == 'f' else 'double')
                        else: args.append('???'); types.append('???')
                    for f in floats[fi:]:                      # floats after the last integer slot
                        args.append(show(freg[f], names, ctor)); types.append(freg[f][2] if freg[f][0] == 'f' else 'double')
                    cname = name.split('::')[0] if '::' in name else name
                    expr = f'{cname}::create({", ".join(args)})'
                    facts[cname] = (pending_new, target, types)
                    reg['r5'] = ('ctor', expr, cname)
                    reg['r3'] = ('ctor', expr, cname)
                    last_ctor = cname
                    pending_new = None
            set_since_call = set(); fset_since_call = set()
            freg = {k: v for k, v in freg.items() if k in ('f30', 'f31', 'f29', 'f28')}   # f1.. do not survive a call
            for k in list(reg):
                if k in ('r3', 'r4', 'r5', 'r6', 'r7', 'r8', 'r9', 'r10', 'r11', 'r12') and reg[k][0] != 'ctor': reg.pop(k)
    print(f'// ---- {cls}::registerGoals ({entry:08X})')
    for prio, expr, which in goals:
        print(f'{which}.addGoal({prio}, {expr});' if which != 'goalSelector' else f'addGoal({prio}, {expr});')
    for s in statics: print(f'// writes a static at 0x{s:08X} ({names.get(s, "unnamed")})')
    print('// ---- goal classes (declarations for ai/Goals.h; trim trailing ??? parameters, name the rest)')
    for g, (size, ctor_addr, types) in facts.items():
        params = ', '.join(f'{t} p{i}' for i, t in enumerate(types[1:], 1)) if types else ''
        print(f'class {g} : public Goal {{ public: static {g}* create(Mob* mob{", " + params if params else ""}); }};   // constructor, size {size}, address {ctor_addr:08X}')
    print()


def kind(v):
    return {'stackstruct': 'ItemList', 'struct': 'ItemList', 'c': 'int', 'addr': 'void*', 'this': 'Mob*', 'global': 'void*'}.get(v[0], '???')


def show(v, names, ctor):
    t = v[0]
    if t == 'this': return 'this'
    if t == 'c': return str(v[1]) if v[1] < 0x80000000 else f'0x{v[1]:08X}'
    if t == 'f': return repr(round(v[1], 6)) if v[2] == 'double' else repr(round(v[1], 6)) + 'f'
    if t == 'addr': return label(v[1], names, ctor)
    if t == 'global': return label(v[1], names, ctor)
    if t == 'struct': return f'*{label(v[1], names, ctor)}'
    if t == 'stackstruct': return '{' + ', '.join(x[0] if x[0] == '?' else show(x, names, ctor) for x in v[1:]) + '}'
    if t == 'stack': return '???'
    return '???'


if __name__ == '__main__':
    main()
