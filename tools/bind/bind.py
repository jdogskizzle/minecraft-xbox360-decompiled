#!/usr/bin/env python3
"""Connects the rewritten game source to the running game.

The source (work/game: game.h, <system>/<Class>.h and .cpp) is plain C++: classes with methods,
no addresses and no hooks. This tool reads the class declarations and writes the glue:

  * a method defined in a .cpp ("rewritten") replaces the game's own function: the glue hooks the
    function that sits in that class's vtable slot (or has that name), checks the new body against the
    game's result, and uses it once the class is switched live (see runtime/sdk.cpp)
  * a method only declared in a header still runs the game's code: the glue defines it as a call
    into the game, by virtual slot when it is virtual (so overrides still apply) and by address otherwise

Addresses come from the executable's vtables and the symbol database; none are written by hand.
A comment `// slot N` after a declaration names a slot the symbol database does not know yet.

    bind.py GAME_DIR OUTPUT.cpp"""
import glob, os, re, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import ROOT, WORK, functions
from match import Hierarchy

CLASS = re.compile(r'^class\s+(\w+)\s*(?::\s*public\s+(\w+))?\s*\{(.*?)^\};', re.M | re.S)
METHOD = re.compile(r'^\s*([\w:*&<> ]+?)\s+(\w+)\(([^)]*)\)\s*;(?:[ \t]*//[ \t]*(.*))?', re.M)


def parse_params(text):
    out = []
    for part in [p.strip() for p in text.split(',') if p.strip() and p.strip() != 'void']:
        m = re.match(r'(.+?)\s*(\w+)$', part)
        out.append((m.group(1).strip(), m.group(2)))
    return out


class Binder:
    """Finds the virtual slot and the address of a class's own implementation of a method."""

    def __init__(self, declared_bases):
        self.declared = declared_bases
        self.h = Hierarchy()
        self.image = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
        self.vtable = {}
        for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
            p = line.rstrip('\n').split('\t')
            if p[0] != 'class' and p[3] == '0': self.vtable[p[0]] = int(p[2], 16)
        self.slot_rows = {}                            # (class, name) -> slot
        for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
            p = line.rstrip('\n').split('\t')
            if not line.startswith('#') and len(p) >= 3 and p[1].isdigit(): self.slot_rows[p[0], p[2]] = int(p[1])
        self.by_name = {}
        for name, address, _ in functions():
            self.by_name.setdefault(name, []).append(address.upper())
        # names given since the last decompilation: the symbol database wins
        for line in open(os.path.join(ROOT, 'symbols', 'tu75.tsv')):
            p = line.rstrip('\n').split('\t')
            if not line.startswith('#') and len(p) >= 3 and p[1] == 'func':
                for name, found in list(self.by_name.items()):
                    if p[0].upper() in found and name != p[2]: found.remove(p[0].upper())
                self.by_name.setdefault(p[2], [])
                if p[0].upper() not in self.by_name[p[2]]: self.by_name[p[2]].append(p[0].upper())

    def chain(self, c):
        out = []
        while c and c not in out:
            out.append(c)
            c = self.declared[c] if c in self.declared else self.h.base.get(c)
        return out

    def slot_of(self, cls, method):
        """(introducing class, slot) when the name is a virtual method of cls, else None; ValueError if unclear"""
        found = {(c, self.slot_rows[c, method]) for c in self.chain(cls) if (c, method) in self.slot_rows}
        if len(found) > 1: raise ValueError(f'{cls}::{method} could be several slots {sorted(found)}')
        return found.pop() if found else None

    def entry(self, cls, slot):
        base = self.vtable.get(cls)
        if base is None: raise ValueError(f'{cls} has no vtable')
        return f'{struct.unpack_from(">I", self.image, base - 0x82000000 + 4 * slot)[0]:08X}'

    def resolve(self, cls, method, comment):
        """-> (slot or None, introducing class or None, address of cls's own implementation)"""
        slot = int(comment) if comment else None
        introducer = cls if comment else None
        if slot is None:
            try:
                found = self.slot_of(cls, method)
            except ValueError as e:
                raise SystemExit(f'{e}; add // slot N')
            if found: introducer, slot = found
        if slot is not None:
            return slot, introducer, self.entry(cls, slot)
        found = self.by_name.get(f'{cls}::{method}', [])
        if len(found) != 1: raise SystemExit(f'{cls}::{method}: {len(found)} functions with that name in the game')
        return None, None, found[0]


def main():
    game, output = sys.argv[1], sys.argv[2]
    headers = sorted(glob.glob(os.path.join(game, '**', '*.h'), recursive=True))
    sources = {p: open(p).read() for p in glob.glob(os.path.join(game, '**', '*.cpp'), recursive=True)}
    defined = set()
    for text in sources.values():
        for m in re.finditer(r'^[\w:*&<> ]+?\s+(\w+)::(\w+)\([^)]*\)\s*(?:const\s*)?\{', text, re.M):
            defined.add((m.group(1), m.group(2)))

    classes = {}                                   # name -> (base, [(ret, name, params, slot comment)])
    for header in headers:
        text = re.sub(r'/\*.*?\*/', '', open(header).read(), flags=re.S)
        for m in CLASS.finditer(text):
            methods = []
            for r in METHOD.finditer(m.group(3)):
                note = r.group(4) or ''
                slot = re.search(r'\bslot (\d+)', note)
                if re.search(r'\bnew\b', note): continue        # new code, not the game's: no binding
                if r.group(1).strip().endswith(':') or r.group(2).startswith('GAME_'): continue   # an access label or a layout macro
                methods.append((r.group(1).strip(), r.group(2), parse_params(r.group(3)), slot.group(1) if slot else None))
            classes[m.group(1)] = (m.group(2), methods, os.path.relpath(header, game))

    binder = Binder({c: v[0] for c, v in classes.items()})
    resolve = binder.resolve
    out = ['// Generated by tools/bind/bind.py from the class headers in work/game. Do not edit.', '#include <mcx/sdk.h>', '#include <mcx/game/String.h>', '#include <mcx/harness.h>']
    out += [f'#include "{info[2]}"' for info in classes.values()] if False else [f'#include "{os.path.relpath(p, game)}"' for p in headers]
    out += ['', 'using namespace mcx;', '']
    stubs, hooks, switches = [], [], set()
    for cls, (base, methods, _) in classes.items():
        for ret, name, params, comment in methods:
            slot, introducer, address = resolve(cls, name, comment)
            sig = ', '.join(f'{t} {n}' for t, n in params)
            text = [(t, n) for t, n in params if t.replace(' ', '') != 'constchar*']
            args = ''.join(f', {n}' if t.replace(' ', '') != 'constchar*' else f', tmp_{n}.get()' for t, n in params)
            types = ''.join(f', {t}' if t.replace(' ', '') != 'constchar*' else ', mcx::game::WString*' for t, _ in params)
            temps = ''.join(f'mcx::game::TempString tmp_{n}({n}); ' for t, n in params if t.replace(' ', '') == 'constchar*')
            fn = f'{cls}_{name}'
            if (cls, name) in defined:
                switches.add(cls)
                hooks.append(f'constexpr Function<0x{address}, {ret}({cls}*{types})> {fn}{{}};')
                body = [f'MCX_OVERRIDE(mod_{cls}, {address}, {fn}, ({cls}* self{"".join(f", {t} {n}" for t, n in params)})) {{']
                call = f'self->{name}({", ".join(n for _, n in params)})'
                orig = f'{fn}.original(self{args})'
                scope = f'    ::mcx::abi::OverrideScope scope_(self, {slot});' if slot is not None else None
                if ret == 'void':
                    body += [f'    if (!mod_{cls}.live()) return {orig};', f'    MCX_RAN(mod_{cls}, "{cls}::{name}");'] + ([scope] if scope else []) + [f'    {call};', '}']
                else:
                    body += ([scope] if scope else []) + [f'    return MCX_CHECK(mod_{cls}, {orig}, {call});', '}']
                hooks += body
                vt = binder.vtable.get(cls)
                if vt and 'const char*' not in sig.replace(' *', '*'):
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addMethod("{cls}::{name}", 0x{vt:08X}, {slot if slot is not None else -1}, {fn}, &{cls}::{name}), 0);')
                hooks.append('')
            else:
                direct = f'constexpr Function<0x{address}, {ret}({cls}*{types})> f{{}}; return f(this{args});'
                if slot is not None and introducer == cls:      # a virtual method this class introduces: dispatch on the object,
                    # unless a rewritten override of it is running on this object (a super call)
                    stubs.append(f'{ret} {cls}::{name}({sig}) {{ {temps}if (abi::inOverride(this, {slot})) {{ {direct} }} return vcall<{ret}>(this, {slot}{args}); }}')
                else:                                           # its own implementation, called directly
                    stubs.append(f'{ret} {cls}::{name}({sig}) {{ {temps}{direct} }}')
    out += ['// ---- the game\'s own code, as calls into it ----'] + stubs + ['']
    out += ['// ---- rewritten methods replace the game\'s ----']
    out += [f'static const Mod mod_{c}("rewrite_{c}", "rewritten {c} class");' for c in sorted(switches)] + ['']
    for line in open(os.path.join(ROOT, 'symbols', 'tu75.tsv')):
        p = line.split('\t')
        if len(p) >= 3 and p[1] == 'label' and p[2].startswith('EntityData::'):
            hooks.append(f'static const int harness_ready_{p[0]} = (::mcx::harness::requireInitialised(0x{p[0]}), 0);')
            kind = 'DataItem_Impl<unsigned_char>' if '(byte' in line else 'DataItem_Impl<int>' if '(int' in line else None
            if kind and binder.vtable.get(kind):
                flag = 'true' if '(byte flag' in line else 'false'      # a flag only ever holds 0 or 1
                hooks.append(f'static const int harness_data_{p[0]} = (::mcx::harness::declareData(0x{p[0]}, 0x{binder.vtable[kind]:08X}, {flag}), 0);')
    noop = binder.by_name.get('Chicken::causeFallDamage', [None])[0]      # a game function that returns at once
    if noop: hooks.append(f'static const int harness_noop = (::mcx::harness::noopFunction(0x{noop}), 0);')
    out += hooks
    os.makedirs(os.path.dirname(output), exist_ok=True)
    open(output, 'w').write('\n'.join(out) + '\n')
    print(f'{len(classes)} classes, {len(defined)} rewritten methods, {len(stubs)} calls into the game -> {output}')


if __name__ == '__main__':
    main()
