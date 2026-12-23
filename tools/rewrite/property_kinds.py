#!/usr/bin/env python3
"""Writes work/game/headers/common/PropertyKinds.h: what differs between the instances of the two property templates.

The game has AbstractProperty<T> and EnumProperty<T> once for every type of value a block property can have. The code of
the instances is the same but for the addresses in it (type descriptors, tables, helpers), so the source has each
template once, and this table gives it the addresses of an instance. They are read from the executable: the tables from
its RTTI, the rest from the code of the instance's own functions."""
import os, re, struct, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import WORK, functions

IMAGE = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
BASE = 0x82000000
CODE = (0x821E0000, 0x82C00000)
HEADER = os.path.join(WORK, 'game', 'headers', 'common', 'PropertyKinds.h')
SLOT = {'getBoxedValue': 4, 'equals': 6, 'hashCode': 7, 'destroyAndDelete': 13}
word = lambda a: struct.unpack_from('>I', IMAGE, a - BASE)[0]


def code(address):
    """(constants built with lis+addi, words read from globals, functions called) in the order of the code"""
    starts = code.starts
    end = next((s for s in starts if s > address), CODE[1])
    regs, built, read, called = {}, [], [], []
    for pc in range(address, end, 4):
        w = word(pc); op, rt, ra, imm = w >> 26, (w >> 21) & 31, (w >> 16) & 31, w & 0xFFFF
        signed = imm - 0x10000 if imm & 0x8000 else imm
        if op == 15 and ra == 0: regs[rt] = (imm << 16) & 0xFFFFFFFF
        elif op == 14 and ra in regs: built.append((regs[ra] + signed) & 0xFFFFFFFF)
        elif op == 32 and ra in regs: read.append((regs[ra] + signed) & 0xFFFFFFFF)
        elif op == 18 and w & 1:
            offset = w & 0x03FFFFFC
            called.append((pc + (offset - 0x04000000 if offset & 0x02000000 else offset)) & 0xFFFFFFFF)
    return built, read, called


def references(tables):
    """table address -> the functions whose code builds that address"""
    import bisect
    found, regs, current = {}, {}, None
    for pc in range(CODE[0], CODE[1], 4):
        f = code.starts[bisect.bisect_right(code.starts, pc) - 1]
        if f != current: current, regs = f, {}
        w = word(pc); op, rt, ra, imm = w >> 26, (w >> 21) & 31, (w >> 16) & 31, w & 0xFFFF
        if op == 15 and ra == 0: regs[rt] = (imm << 16) & 0xFFFFFFFF
        elif op == 14 and ra in regs:
            value = (regs[ra] + (imm - 0x10000 if imm & 0x8000 else imm)) & 0xFFFFFFFF
            if value in tables: found.setdefault(value, set()).add(f)
    return found


def callers(targets):
    """function address -> the functions that call it"""
    import bisect
    found = {t: set() for t in targets}
    for pc in range(CODE[0], CODE[1], 4):
        w = word(pc)
        if w >> 26 != 18 or not w & 1: continue
        offset = w & 0x03FFFFFC
        target = (pc + (offset - 0x04000000 if offset & 0x02000000 else offset)) & 0xFFFFFFFF
        if target in found: found[target].add(code.starts[bisect.bisect_right(code.starts, pc) - 1])
    return found


def state_accessors():
    """value type -> {'getFrom': , 'setOn': } : BlockState::getValue<T> and setValue<T>, all with the code of the ones for a direction"""
    end = dict(zip(code.starts, code.starts[1:]))
    def shape(address):
        stop, out = end.get(address, address), []
        while stop > address and word(stop - 4) == 0: stop -= 4
        for pc in range(address, stop, 4):
            w = word(pc); op = w >> 26
            if op in (14, 15): w &= 0xFFFF0000                        # an address being built
            elif op in (34, 32, 36, 38): w &= 0x03FFFFFF              # a byte (bool) or a word
            elif op == 18: w = op << 26
            out.append(w)
        return out
    found = {}
    for name, example in (('getFrom', 0x82222998), ('setOn', 0x82222B48)):
        wanted, size = shape(example), end[example] - example
        for a in code.starts[:-1]:
            if end[a] - a <= size + 8 and shape(a) == wanted: found.setdefault(code(a)[0][0], {})[name] = a
    return found


def kind_name(game):
    if game in ('bool', 'int'): return game.capitalize()
    text = game.replace('_const', '').rstrip('*')
    return {'Direction': 'Direction', 'DyeColor': 'DyeColor'}.get(text) or re.sub(r'Block(?=::)', '', text).replace('::', '')


def main():
    code.starts = sorted(int(a, 16) for _, a, _ in functions())
    tables, converted = {}, {}
    for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
        p = line.rstrip('\n').split('\t')
        m = re.match(r'(AbstractProperty|EnumProperty)<(.*)>$', p[0])
        if m2 := re.match(r'BlockStatePredicate::PredicateConversion<(.*)>$', p[0]): converted[m2.group(1)] = int(p[2], 16)
        if m and p[3] == '0': tables.setdefault(m.group(2), {})[m.group(1)] = int(p[2], 16)
    property_type = 0x82C16630
    accessors = state_accessors()
    users = references({t for v in tables.values() for t in v.values()})
    entry = lambda table, name: word(table + 4 * SLOT[name])
    out = ['// Written by tools/rewrite/property_kinds.py. Do not edit.',
           '// What differs between the instances of AbstractProperty and EnumProperty: one kind for every type a block property can have.',
           '#pragma once', '#include <cstdint>', '', 'namespace property {']
    enums, conversions = [], []
    makers = {n: int(a, 16) for n, a, _ in functions() if 'PredicateConversion<' in n and not n.endswith('vfunc_0')}
    constructors = {}
    for game, v in tables.items():
        if 'EnumProperty' in v: constructors[game] = (users[v['EnumProperty']] - {code(entry(v['EnumProperty'], 'destroyAndDelete'))[2][0]}).pop()
    called = callers(set(constructors.values()))
    creators = {game: next(iter(called[a])) for game, a in constructors.items() if len(called[a]) == 1}
    makes_set = callers({0x8259A8D0})[0x8259A8D0]
    wrappers = {game: [f for f in fs if f in makes_set] for game, a in creators.items() for fs in [callers({a})[a]]}
    for game in sorted(tables, key=kind_name):
        a, e = tables[game]['AbstractProperty'], tables[game].get('EnumProperty')
        built = code(entry(a, 'getBoxedValue'))[0]
        rows = [('valueType', built[0]), ('boxedVtable', built[1]),
                ('abstractType', next(x for x in code(entry(a, 'equals'))[0] if x != property_type)), ('abstractVtable', a)]
        if e:
            enums.append(kind_name(game))
            destroy = code(entry(e, 'destroyAndDelete'))[2][0]
            construct = users[e] - {destroy}
            if len(construct) != 1 or construct != users[a]: sys.exit(f'{game}: constructors {construct}')
            hashing = code(entry(e, 'hashCode'))[2][1]
            rows += [('enumType', next(x for x in code(entry(e, 'equals'))[0] if x != property_type)), ('enumVtable', e),
                     ('abstractEquals', entry(a, 'equals')), ('construct', construct.pop()), ('destroy', destroy),
                     ('hashValues', hashing), ('hasherMade', code(hashing)[1][0])]
            made = called[constructors[game]]
            if len(made) == 1: rows.append(('createFromArray' if game == 'DyeColor_const*' else 'create', made.pop()))      # a direction property has functions of its own
            counted = []
            for wrapper in wrappers.get(game, []):
                count = [word(pc) & 0xFFFF for pc in range(wrapper, wrapper + 0x80, 4) if word(pc) >> 16 == 0x3BE0]          # li r31
                counted.append((count[0] if count else 1, wrapper))                             # no loop for one value
            for prefix, (count, wrapper) in zip(('', 'some'), sorted(counted, reverse=True)):
                rows += [('createFromSomeValues' if prefix else 'createFromValues', wrapper), ('someValueCount' if prefix else 'valueCount', count)]
        else:
            own = {'bool': 0x82246590, 'int': 0x823C67F0}[game]           # BooleanProperty's and IntegerProperty's hashCode
            hashing = code(own)[2][1]
            rows += [('hashValues', hashing), ('hasherMade', code(hashing)[1][0])]
        rows += accessors.get(built[0], {}).items()
        if game in converted:
            conversions.append(kind_name(game))
            rows.append(('conversionVtable', converted[game]))
            rows += [('addCondition', a) for n, a in makers.items() if f'<{game}>' in n]
        out.append(f'struct {kind_name(game)} {{   // instance {game}')
        out.append(f'    using Value = {"uint8_t" if game == "bool" else "uint32_t"};')
        if e: out.append(f'    static constexpr uint32_t nameable = {4 if game == "Direction::Axis*" else 0};      // where in a value the base is that has its name')
        out += [f'    static constexpr uint32_t {n} = 0x{v:08X};' for n, v in rows]
        out.append('};')
    out += ['}', '', '// f(kind) for every kind an EnumProperty has', '#define EACH_ENUM_PROPERTY(f) \\']
    out += [f'    f({n}) \\' for n in enums[:-1]] + [f'    f({enums[-1]})']
    out += ['', '// f(kind) for every kind a block state predicate has conditions on', '#define EACH_CONDITION(f) \\'] + [f'    f({n}) \\' for n in conversions[:-1]] + [f'    f({conversions[-1]})']
    open(HEADER, 'w').write('\n'.join(out) + '\n')
    print(f'{len(tables)} kinds, {len(enums)} of them enums -> {HEADER}')


if __name__ == '__main__':
    main()
