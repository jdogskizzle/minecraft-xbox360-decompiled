#!/usr/bin/env python3
"""Prints a game function's PowerPC instructions, with the numbers they load resolved.

    asm.py <address or Class::method> [--raw]

Reads the instruction comments in the recompiled source (work/recomp/ppc) and, for each
`lis rX,hi` followed by a load or `addi` using rX, shows the constant or global it refers to:
floats and doubles with their values, 32-bit words, symbol names for addresses in the symbol
database, virtual calls as vtable slot numbers (with the slot's name when it has one). Use it
when the decompiled output might hide a detail: single or double precision, a clamp, the width
of a load, an argument left unset."""
import glob, os, re, struct, sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
WORK = os.environ.get('MCX_WORK_DIR') or os.path.join(ROOT, 'work')
IMAGE = None


def image():
    global IMAGE
    if IMAGE is None: IMAGE = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
    return IMAGE


def read(address, fmt, size):
    off = address - 0x82000000
    data = image()
    if off < 0 or off + size > len(data): return None
    return struct.unpack_from('>' + fmt, data, off)[0]


def symbols():
    names, slots = {}, {}
    for line in open(os.path.join(ROOT, 'symbols', 'tu75.tsv')):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and not line.startswith('#'):
            try: names[int(p[0], 16)] = p[2]
            except ValueError: pass
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and p[1].isdigit(): slots.setdefault(int(p[1]), []).append(f'{p[0]}::{p[2]}')
    return names, slots


def find(target):
    names, _ = symbols()
    if re.fullmatch(r'[0-9A-Fa-f]{8}', target): return int(target, 16)
    for a, n in names.items():
        if n == target: return a
    sys.path.insert(0, os.path.join(ROOT, 'tools', 'analysis'))
    from decomp import functions
    for n, ad, _ in functions():
        if n == target: return int(ad, 16)
    sys.exit(f'{target}: not in the symbol database or the decompiled output')


def source(address):
    pat = f'PPC_FUNC_IMPL(__imp__sub_{address:08X})'
    for path in glob.glob(os.path.join(WORK, 'recomp', 'ppc', 'ppc_recomp.*.cpp')):
        text = open(path).read()
        i = text.find(pat)
        if i < 0: continue
        j = text.find('\n}\n', i)
        return text[i:j]
    sys.exit(f'{address:08X}: not found in the recompiled source')


def main():
    if len(sys.argv) < 2: sys.exit(__doc__)
    address = find(sys.argv[1])
    names, slots = symbols()
    body = source(address)
    regs = {}                                    # rX -> address built by lis/addi so far
    print(f'{address:08X} {names.get(address, "")}')
    for m in re.finditer(r'^\t// (.*)$', body, re.M):
        ins = m.group(1).strip()
        note = ''
        mm = re.match(r'lis (r\d+),(-?\d+)', ins)
        if mm: regs[mm.group(1)] = (int(mm.group(2)) << 16) & 0xFFFFFFFF
        mm = re.match(r'(lfs|lfd|lwz|lbz|lhz|lha|addi|stw|stfs|stfd|stb|sth) (\w+),(-?\d+)\((r\d+)\)', ins) or re.match(r'(addi) (\w+),(r\d+),(-?\d+)', ins)
        if mm:
            if mm.group(1) == 'addi' and mm.group(3).startswith('r'):
                base, off = regs.get(mm.group(3)), int(mm.group(4))
                if base is not None:
                    a = (base + off) & 0xFFFFFFFF
                    note = f'= 0x{a:08X}' + (f' {names[a]}' if a in names else '')
                    regs[mm.group(2)] = a
            else:
                op, dst, off, base = mm.group(1), mm.group(2), int(mm.group(3)), regs.get(mm.group(4))
                if base is not None:
                    a = (base + off) & 0xFFFFFFFF
                    label = f' {names[a]}' if a in names else ''
                    if op == 'lfs': note = f'float {struct.unpack(">f", struct.pack(">I", read(a, "I", 4) or 0))[0]!r} at 0x{a:08X}{label}'
                    elif op == 'lfd': note = f'double {struct.unpack(">d", struct.pack(">Q", read(a, "Q", 8) or 0))[0]!r} at 0x{a:08X}{label}'
                    elif op in ('lwz', 'lbz', 'lhz', 'lha'):
                        v = read(a, 'I', 4)
                        note = f'global 0x{a:08X}{label}' + (f' (holds 0x{v:08X})' if v is not None and not label else '')
                        regs.pop(dst, None)
                    else: note = f'0x{a:08X}{label}'
        mm = re.match(r'lwz (r\d+),(\d+)\((r\d+)\)', ins)
        if mm and mm.group(3) not in regs and int(mm.group(2)) % 4 == 0 and int(mm.group(2)) >= 64:
            slot = int(mm.group(2)) // 4
            note = note or f'(slot {slot}? {", ".join(slots.get(slot, [])[:3])})'
        mm = re.match(r'bl 0x([0-9a-f]+)', ins)
        if mm: a = int(mm.group(1), 16); note = names.get(a, '')
        print(f'  {ins:34} {note}')


if __name__ == '__main__':
    main()
