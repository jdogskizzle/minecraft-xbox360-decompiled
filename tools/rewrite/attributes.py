#!/usr/bin/env python3
"""Writes registerAttributes (and the eye-height methods the database mislabelled as registerAttributes) from machine code.

    attributes.py [--dry]     for every `Class::registerAttributes` not rewritten yet

registerAttributes is a parent call followed by `getAttribute(attribute)->setBaseValue(value)` pairs (and
`getAttributes()->registerAttribute(attribute)`); the eye-height shape is `isBaby() ? height : constant`.
Anything else is left alone. Attributes without a label are listed so they can be named."""
import os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, HERE)
from decomp import WORK, functions
import asm, emit
from constants import registry_names


WHY = []


def float32(x): return struct.unpack('>f', struct.pack('>f', x))[0]


def number(d, single):
    """a literal for a constant: a float literal when the game widened a float, else a double"""
    if single or d == float32(d):
        for digits in range(1, 10):
            s = f'{d:.{digits}g}'
            if float32(float(s)) == d:
                text = repr(float(s))
                if float(s) == d and not single: return text
                return text + 'f'
    return repr(d)


def parse(address, names, attributes):
    body = asm.source(address)
    ins = [m.group(1).strip() for m in re.finditer(r'^\t// (.*)$', body, re.M)]
    if any(i.startswith('lwz') and ',1044(' in i for i in ins) and any('lfs f1,412(r31)' in i for i in ins):
        for i in ins:
            m = re.match(r'lis (r\d+),(-?\d+)', i)
            n = re.match(r'lfs f1,(-?\d+)\((r\d+)\)', i)
            if m: lis = (int(m.group(2)) << 16) & 0xFFFFFFFF
            if n and 'r31' not in i and ins.index(i) > 10:
                at = (lis + int(n.group(1))) & 0xFFFFFFFF
                v = struct.unpack('>f', struct.pack('>I', asm.read(at, 'I', 4)))[0]
                return ('eye', number(float32(v), True))
        return None
    regs, kinds, statements, current, value, missing = {}, [], [], None, None, []
    offset = None
    for i in ins:
        w = re.match(r'(?:mr|li|addi|lwz|clrlwi|ld|lbz) (r\d+),', i)
        if w and not i.startswith('lis'): pending_drop = w.group(1)
        else: pending_drop = None
        if i.startswith(('mflr', 'mtlr', 'stw r12', 'lwz r12', 'blr', 'stwu', 'addi r1', 'std', 'stfd', 'lfd f3', 'b 0x82b8e6')): continue
        if i.startswith(('mr ', 'ld ', 'li ', 'addi ', 'clrlwi')):
            regs.pop(pending_drop, None); continue
        m = re.match(r'lis (r\d+),(-?\d+)', i)
        if m: regs[m.group(1)] = (int(m.group(2)) << 16) & 0xFFFFFFFF; continue
        m = re.match(r'lwz (r\d+),(-?\d+)\((r\d+)\)', i)
        if m:
            dst, off, base = m.group(1), int(m.group(2)), m.group(3)
            if base in regs:
                at = (regs[base] + off) & 0xFFFFFFFF
                regs.pop(dst, None)
                if at in attributes: current = ('attr', attributes[at])
                elif dst == 'r4': current = ('unknown', at); missing.append(at)
            else:
                regs.pop(dst, None)
                if off in (1292, 1296, 12): offset = off
            continue
        m = re.match(r'(lfd|lfs) f1,(-?\d+)\((r\d+)\)', i)
        if m and m.group(3) in regs:
            at = (regs[m.group(3)] + int(m.group(2))) & 0xFFFFFFFF
            if m.group(1) == 'lfd': value = number(struct.unpack('>d', struct.pack('>Q', asm.read(at, 'Q', 8)))[0], False)
            else: value = number(float32(struct.unpack('>f', struct.pack('>I', asm.read(at, 'I', 4)))[0]), True)
            continue
        m = re.match(r'bl 0x([0-9a-f]+)', i)
        if m:
            name = names.get(int(m.group(1), 16), '')
            if name.endswith('::registerAttributes'):
                statements.append(f'{name.rsplit("::", 1)[0]}::registerAttributes();'); continue
            if re.search(r'::generateRandom\w+$', name): value = name.rsplit('::', 1)[1] + '()'; continue
            WHY.append('bl ' + name); return None
        if i == 'bctrl':
            if offset == 1292: kinds.append('get')
            elif offset == 1296: kinds.append('map')
            elif offset == 12 and kinds and kinds[-1] == 'get':
                kinds.pop(); statements.append(f'getAttribute({current[1]})->setBaseValue({value});')
            elif offset == 12 and kinds and kinds[-1] == 'map':
                kinds.pop(); statements.append(f'getAttributes()->registerAttribute({current[1]});')
            else: WHY.append('bctrl offset %s kinds %s' % (offset, kinds)); return None
            offset = None; continue
        if i.startswith(('mtctr', 'cmp')): continue
        WHY.append(i); return None
    if missing or not statements or kinds: return ('missing', missing) if missing else None
    return ('attributes', statements)


def main():
    dry = '--dry' in sys.argv
    done = set()
    folder = os.path.join(WORK, 'recomp', 'gen', 'game', 'glue')
    text = ''.join(open(os.path.join(folder, n)).read() for n in sorted(os.listdir(folder)) if n.endswith('.cpp'))
    for m in re.finditer(r'MCX_OVERRIDE(?:_BEHIND)?\(mod_\w+, ([0-9A-Fa-f]{8}),', text): done.add(int(m.group(1), 16))
    names, _ = asm.symbols()
    for n, a, _ in functions(): names.setdefault(int(a, 16), n)
    attributes = {a: f'Attributes::{m}' for a, (o, m, e, obj) in registry_names().items() if o == 'Attributes'}
    wrote = missing_all = skipped = 0
    unknown = {}
    for name, address, _ in sorted(functions(), key=lambda f: f[0]):
        if not name.endswith('::registerAttributes') or name.count('::') != 1: continue
        a = int(address, 16)
        if a in done: continue
        cls = name.split('::')[0]
        try: result = parse(a, names, attributes)
        except SystemExit: result = None
        if not result: skipped += 1; continue
        if result[0] == 'missing':
            for u in result[1]: unknown.setdefault(u, []).append(cls)
            missing_all += 1; continue
        if dry: print(cls, result); wrote += 1; continue
        if result[0] == 'eye':
            if emit.declared(cls, 'getEyeHeight'): continue
            emit.add_method(cls, 'float getEyeHeight();', f'// A baby is as tall as it is; a grown {cls} sees from {result[1]} up.\nfloat {cls}::getEyeHeight() {{\n    return isBaby() ? bbHeight : {result[1]};\n}}')
        else:
            if emit.declared(cls, 'registerAttributes'): continue
            sup = [s for s in result[1] if s.endswith('::registerAttributes();') and not s.startswith('get')]
            body = '\n'.join('    ' + s for s in result[1])
            emit.add_method(cls, 'void registerAttributes();', f'void {cls}::registerAttributes() {{\n{body}\n}}')
            for s in sup:                                       # a parent called by name must declare the method, or the call binds to a grandparent
                parent = s.split('::')[0]
                if parent not in ('Mob', 'LivingEntity', 'Entity') and not emit.declared(parent, 'registerAttributes'):
                    h = emit.header_of(parent); t = open(h).read()
                    mm = re.search(rf'^class\s+{parent}\b[^{{]*\{{', t, re.M); end = t.index('\n};', mm.end())
                    open(h, 'w').write(t[:end] + '\n    void registerAttributes();' + t[end:])
        wrote += 1
    import collections
    print('why not:', collections.Counter(re.sub(r'\\d+', 'N', w)[:40] for w in WHY).most_common(12))
    print(f'{wrote} written, {skipped} not of these shapes, {missing_all} need attribute labels')
    for at, classes in sorted(unknown.items()): print(f'  attribute 0x{at:08X} used by {", ".join(sorted(set(classes))[:6])}')


if __name__ == '__main__':
    main()
