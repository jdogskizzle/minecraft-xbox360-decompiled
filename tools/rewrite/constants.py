#!/usr/bin/env python3
"""Writes the plain-C++ source of methods whose whole body is "return a constant", "return a
named global" or "do nothing". The machine code of such a method has one of a few exact shapes,
so the C++ is read straight from it (names of globals from the symbol database).

Output goes into work/game as ordinary source: a class that is not declared yet gets
entity/<Class>.h and .cpp; a class that is gets the new declarations and definitions added.
Nothing existing is changed or overwritten, so edit the result freely. Each method is later
checked against the game's own code by the glue (tools/bind).

    constants.py [FAMILY]          default: Entity"""
import atexit, collections, glob, os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
for sub in ('analysis', 'java', 'bind'):
    sys.path.insert(0, os.path.join(HERE, '..', sub))
from decomp import ROOT, WORK, functions
from match import Hierarchy
from bind import Binder, CLASS, METHOD
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout

GAME = os.path.join(WORK, 'game')
AUTO = re.compile(r'(^|::)(vfunc_|Function_|FUN_|thunk_)')
IDENT = re.compile(r'^[A-Za-z_]\w*$')
NOTE = '// Generated from the game\'s code by tools/rewrite/constants.py; edit freely, it is not regenerated.\n'


def machine_code(addresses):
    ops = {}
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        cur, o = None, []
        for line in open(path):
            m = re.match(r'PPC_FUNC_IMPL\(__imp__sub_(\w+)\)', line)
            if m:
                cur, o = m.group(1).lower(), []
                continue
            if cur is None: continue
            s = line.strip()
            if s.startswith('// ') and not s.startswith('// ERROR'): o.append(s[3:])
            elif line.startswith('}'):
                if cur in addresses and len(o) <= 4: ops[cur] = o
                cur = None
    return ops


def registry_names():
    """address -> (registry, member, element type, is_object)"""
    out, owner = {}, None
    for line in open(os.path.join(WORK, 'recomp', 'gen', 'mcx', 'gen', 'registries.h')):
        m = re.match(r'struct (\w+) \{', line)
        if m: owner = m.group(1)
        m = re.search(r'(Global|Object)<(\w+), 0x([0-9A-Fa-f]+)> (\w+)\{\}', line)
        if m: out[int(m.group(3), 16)] = (owner, m.group(4), m.group(2), m.group(1) == 'Object')
    return out


def signed16(n): return n - 0x10000 if n >= 0x8000 else n


def float_text(v):
    for digits in range(1, 10):
        t = f'{v:.{digits}g}'
        if struct.unpack('>f', struct.pack('>f', float(t)))[0] == v:
            return t if any(c in t for c in '.eE') else t + '.0'
    return repr(v)


def main():
    family = sys.argv[1] if len(sys.argv) > 1 else 'Entity'
    h = Hierarchy()
    members = h.members(family)
    image = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
    by_address = {}
    for name, address, text in functions():
        if '::' in name and (not AUTO.search(name) or re.fullmatch(r'vfunc_\d+', name.rsplit('::', 1)[1])) and name.rsplit('::', 1)[0] in members:
            cls, method = name.rsplit('::', 1)
            if IDENT.match(cls) and IDENT.match(method) and method != cls and method not in ('create', 'Entity'):
                by_address[address.lower()] = (cls, method, text.split('{', 1)[0])
    # a method is called what the current slot table calls the slot the class's vtable keeps it in (the decompiled name can be stale)
    slot_name = {}
    for c, m in Binder({}).slot_rows: pass
    probe = Binder({})
    for (c, m), numbers in probe.slot_rows.items():
        for n in numbers: slot_name[c, n] = m
    for address, (cls, method, head) in list(by_address.items()):
        for c in probe.chain(cls):
            hit = [n for (cc, n), nm in slot_name.items() if cc == c and probe.vtable.get(cls) and probe.entry(cls, n) == address.upper()] if False else []
        try:
            vt = probe.vtable.get(cls)
            if vt is None: continue
            slots = [n for n in range(0, 700) if probe.entry(cls, n) == address.upper()]
        except Exception:
            continue
        for n in slots:
            for c in probe.chain(cls):
                if (c, n) in slot_name and slot_name[c, n] != method:
                    by_address[address] = (cls, slot_name[c, n], head); break
            else: continue
            break
    counts = collections.Counter((c, m) for c, m, _ in by_address.values())
    ops = machine_code(by_address)
    names = registry_names()

    # ---- what each tiny method returns ----
    found = {}                                  # (class, method) -> (return type, expression)
    for address, o in ops.items():
        cls, method, head = by_address[address]
        if counts[cls, method] != 1: continue
        shape = ' ; '.join(o)
        ret = re.search(r'^(?:/\*.*?\*/\s*)?(.+?)\s+(?:__thiscall\s+)?(?:[\w:<>*]+::)?\w+\(', head, re.S)
        ghidra = ret.group(1).strip() if ret else ''
        boolean = ghidra in ('bool', 'undefined1', 'byte', 'char', 'uchar')
        value = None
        if shape == 'blr':
            found[cls, method] = ('void', None); continue
        if (m := re.fullmatch(r'li r3,(-?\d+) ; blr', shape)): value = int(m.group(1)) & 0xFFFFFFFF
        elif (m := re.fullmatch(r'lis r3,(-?\d+) ; blr', shape)): value = (int(m.group(1)) << 16) & 0xFFFFFFFF
        elif (m := re.fullmatch(r'lis r3,(-?\d+) ; ori r3,r3,(\d+) ; blr', shape)): value = ((int(m.group(1)) << 16) | int(m.group(2))) & 0xFFFFFFFF
        elif (m := re.fullmatch(r'li r3,(-?\d+) ; oris r3,r3,(\d+) ; blr', shape)): value = ((int(m.group(1)) & 0xFFFFFFFF) | (int(m.group(2)) << 16)) & 0xFFFFFFFF
        elif (m := re.fullmatch(r'lis r\d+,(-?\d+) ; lwz r3,(-?\d+)\(r\d+\) ; blr', shape)):
            target = ((int(m.group(1)) << 16) + int(m.group(2))) & 0xFFFFFFFF
            if target in names and not names[target][3]:
                owner, member, element, _ = names[target]
                found[cls, method] = (f'{element}*', f'{owner}::{member}'); continue
        elif (m := re.fullmatch(r'lis r\d+,(-?\d+) ; addi r3,r\d+,(-?\d+) ; blr', shape)):
            target = ((int(m.group(1)) << 16) + int(m.group(2))) & 0xFFFFFFFF
            if target in names and names[target][3]:
                owner, member, element, _ = names[target]
                found[cls, method] = (f'{element}*', f'{owner}::{member}'); continue
        elif shape == 'lfs f1,412(r3) ; blr':
            found[cls, method] = ('float', 'bbHeight'); continue
        elif (m := re.fullmatch(r'lis r\d+,(-?\d+) ; lfs f1,(-?\d+)\(r\d+\) ; blr', shape)):
            at = ((int(m.group(1)) << 16) + int(m.group(2))) & 0xFFFFFFFF
            found[cls, method] = ('float', float_text(struct.unpack_from('>f', image, at - 0x82000000)[0]) + 'f'); continue
        elif (m := re.fullmatch(r'lis r\d+,(-?\d+) ; lfd f1,(-?\d+)\(r\d+\) ; blr', shape)):
            at = ((int(m.group(1)) << 16) + int(m.group(2))) & 0xFFFFFFFF
            v = struct.unpack_from('>d', image, at - 0x82000000)[0]
            found[cls, method] = ('double', repr(v)); continue
        if value is None: continue
        if boolean:
            if value in (0, 1): found[cls, method] = ('bool', 'true' if value else 'false')
        elif value >= 0x80000000 and ghidra not in ('int', 'longlong'):
            found[cls, method] = ('uint32_t', f'0x{value:X}')
        else:
            signed = value - (1 << 32) if value >= 0x80000000 else value
            found[cls, method] = ('int32_t', str(signed) if abs(signed) < 0x10000 else f'0x{value:X}')

    # ---- keep only methods that bind to the right function ----
    declared = {}                               # class -> (base, header path), from the existing headers
    for header in glob.glob(os.path.join(GAME, '**', '*.h'), recursive=True):
        text = re.sub(r'/\*.*?\*/', '', open(header).read(), flags=re.S)
        for m in CLASS.finditer(text):
            declared[m.group(1)] = (m.group(2), header, set(r.group(2) for r in METHOD.finditer(m.group(3))))
    binder = Binder({c: v[0] for c, v in declared.items()})
    addresses = {(c, m): a for a, (c, m, _) in by_address.items()}
    keep = {}
    slots_needed = {}                           # (class, method) -> slot, written as a comment when the name is ambiguous
    for (cls, method), body in found.items():
        if method in declared.get(cls, (0, 0, set()))[2]: continue
        ambiguous = False
        try:
            if (um := re.fullmatch(r'vfunc_(\d+)', method)):          # a slot nobody has named yet: the name is its number
                slot, ambiguous = (cls, int(um.group(1))), True
            else:
                slot = binder.slot_of(cls, method)
        except ValueError:
            # the name sits on several slots: take the one the class's own vtable points at this function from
            options = {(c, n) for c in binder.chain(cls) for n in binder.slot_rows.get((c, method), ())}
            options = [o for o in options if binder.entry(cls, o[1]) == addresses[cls, method].upper()]
            if len(options) != 1: continue
            slot, ambiguous = options[0], True
        if slot is None or binder.entry(cls, slot[1]) != addresses[cls, method].upper(): continue
        keep[cls, method] = body
        if ambiguous: slots_needed[cls, method] = slot[1]

    # ---- write the source ----
    def base_of(c): return declared[c][0] if c in declared else h.base.get(c)

    def ensure(c):
        """the header that declares class c, creating it (and its bases') when missing"""
        if c in declared: return declared[c][1]
        base = h.base.get(c)
        include = '#include "game.h"' if not base else None
        if base and IDENT.match(base):
            include = f'#include "{os.path.relpath(ensure(base), os.path.join(GAME, "headers"))}"'
        elif base:
            base = None; include = '#include "game.h"'
        path = os.path.join(GAME, 'headers', 'entity', f'{c}.h')
        atexit.register(layout.relayout, False)         # the class moves into its family's folder when the tool is done
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, 'w').write(f'{NOTE}#pragma once\n{include}\n\nclass {c}{" : public " + base if base else ""} {{\npublic:\n}};\n')
        declared[c] = (base, path, set())
        return path

    by_class = collections.defaultdict(list)
    for (cls, method), body in sorted(keep.items()): by_class[cls].append((method, body))
    written = 0
    for cls, methods in sorted(by_class.items()):
        header = ensure(cls)
        text = open(header).read()
        m = re.search(rf'^class\s+{cls}\b[^{{]*\{{', text, re.M)
        end = text.index('\n};', m.end())
        decl = ''.join(f'    {ret} {name}();' + (f'    // slot {slots_needed[cls, name]}' if (cls, name) in slots_needed else '') + '\n' for name, (ret, _) in methods)
        text = text[:end] + '\n' + decl.rstrip('\n') + text[end:] if '\npublic:\n' in text[m.start():end] or True else text
        open(header, 'w').write(text)
        source = None
        for cand in glob.glob(os.path.join(GAME, '**', '*.cpp'), recursive=True):
            if re.search(rf'^[\w*:<> ]+\s{cls}::', open(cand).read(), re.M): source = cand; break
        source = source or os.path.join(GAME, 'src', 'entity', f'{cls}.cpp')
        new = not os.path.exists(source)
        defs = ''
        for name, (ret, expr) in methods:
            defs += f'{ret} {cls}::{name}() {{\n' + (f'    return {expr};\n' if expr is not None else '') + '}\n\n'
        with open(source, 'a') as f:
            if new: f.write(f'{NOTE}#include "{os.path.relpath(header, os.path.join(GAME, "headers"))}"\n\n')
            f.write(defs)
        written += len(methods)
    print(f'{len(found)} methods have the shape; {written} written in {len(by_class)} classes '
          f'({len(found) - written} left out: already declared, or not a clearly named virtual method)')


if __name__ == '__main__':
    main()
