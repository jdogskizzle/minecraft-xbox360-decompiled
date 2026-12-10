#!/usr/bin/env python3
"""Find the jump tables (switch statements) of an Xbox 360 executable for XenonRecomp.

usage: switch_tables.py <flat image (.exe from xexinfo --extract-pe)> <out.toml> <function starts>
  <function starts>: one hex address per line (from Ghidra's analysis)

Also prints, to stdout, a `functions = [...]` TOML array of explicit function boundaries for
the functions whose .pdata entries the compiler split (a switch's cases spill into what
.pdata calls the next function), for XenonRecomp's main configuration.

XenonAnalyse matches fixed instruction sequences that this game's compiler output does not
follow, so instead: for every bctr preceded (in straight-line code) by `cmplwi crN, rI, imm`
and a branch on that compare to the default case, run the instructions between the branch
and the bctr with rI = 0 .. count-1 in a tiny interpreter that reads the image. That works
for absolute, byte/halfword-offset and shifted tables alike. A bctr not preceded by such a
bound check is an ordinary indirect call and is left alone."""
import struct, sys

BCTR = 0x4E800420
img_path, out_path, starts_path = sys.argv[1:4]
BASE = 0x82000000
fn_starts = sorted(int(l, 16) for l in open(starts_path) if l.strip())
img = open(img_path, 'rb').read()
W = struct.unpack('>%dI' % (len(img) // 4), img[:len(img) // 4 * 4])

def mem(addr, size):
    off = addr - BASE
    if not 0 <= off <= len(img) - size: raise ValueError('out of image')
    return int.from_bytes(img[off:off + size], 'big')

def s16(v): return v - 0x10000 if v & 0x8000 else v
def rotl(v, n): return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF if n else v
def mask(mb, me):
    m = 0
    for b in range(32):
        if (mb <= me and mb <= b <= me) or (mb > me and (b >= mb or b <= me)): m |= 1 << (31 - b)
    return m

class Unknown(Exception): pass

def step(w, R):
    """Execute one instruction on register dict R (absent = unknown). Returns the register
    it defines, or raises Unknown for anything it cannot model."""
    op = w >> 26; rd = (w >> 21) & 31; ra = (w >> 16) & 31; rb = (w >> 11) & 31; imm = w & 0xFFFF
    def g(r):
        if r not in R: raise Unknown
        return R[r]
    if op == 14: R[rd] = ((g(ra) if ra else 0) + s16(imm)) & 0xFFFFFFFF              # addi / li
    elif op == 15: R[rd] = ((g(ra) if ra else 0) + (imm << 16)) & 0xFFFFFFFF          # addis / lis
    elif op == 24: R[ra] = g(rd) | imm                                                # ori
    elif op == 21:                                                                    # rlwinm
        sh, mb, me = rb, (w >> 6) & 31, (w >> 1) & 31
        R[ra] = rotl(g(rd), sh) & mask(mb, me)
    elif op in (32, 34, 40, 42):                                                      # lwz lbz lhz lha
        size = {32: 4, 34: 1, 40: 2, 42: 2}[op]
        v = mem(((g(ra) if ra else 0) + s16(imm)) & 0xFFFFFFFF, size)
        R[rd] = (v - 0x10000 if v & 0x8000 else v) & 0xFFFFFFFF if op == 42 else v
    elif op == 31:
        xo = (w >> 1) & 0x3FF
        ea = lambda: ((g(ra) if ra else 0) + g(rb)) & 0xFFFFFFFF
        if xo == 23: R[rd] = mem(ea(), 4)                                             # lwzx
        elif xo == 87: R[rd] = mem(ea(), 1)                                           # lbzx
        elif xo == 279: R[rd] = mem(ea(), 2)                                          # lhzx
        elif xo == 343: v = mem(ea(), 2); R[rd] = (v - 0x10000 if v & 0x8000 else v) & 0xFFFFFFFF  # lhax
        elif xo == 266: R[rd] = (g(ra) + g(rb)) & 0xFFFFFFFF                          # add
        elif xo == 40: R[rd] = (g(rb) - g(ra)) & 0xFFFFFFFF                           # subf
        elif xo == 444: R[ra] = g(rd) | g(rb)                                         # or / mr
        elif xo == 954: v = g(rd) & 0xFF; R[ra] = (v - 0x100 if v & 0x80 else v) & 0xFFFFFFFF  # extsb
        elif xo == 922: v = g(rd) & 0xFFFF; R[ra] = (v - 0x10000 if v & 0x8000 else v) & 0xFFFFFFFF  # extsh
        elif xo == 24: R[ra] = (g(rd) << (g(rb) & 63)) & 0xFFFFFFFF if g(rb) & 63 < 32 else 0  # slw
        elif xo == 467 and ((w >> 11) & 0x3FF) == (9 << 5): R['ctr'] = g(rd)          # mtctr
        else: raise Unknown
    elif op == 30 and ((w >> 2) & 7) == 0:                                            # rldicl (clrldi)
        sh = ((w >> 11) & 31) | ((w >> 1) & 1) << 5; mb = ((w >> 6) & 31) | ((w >> 5) & 1) << 5
        v = g(rd); v = ((v << sh) | (v >> (64 - sh))) & 0xFFFFFFFFFFFFFFFF if sh else v
        R[ra] = (v & ((1 << (64 - mb)) - 1)) & 0xFFFFFFFF
    else: raise Unknown

STORES_D = {36, 37, 38, 39, 44, 45, 52, 53, 54, 55, 62}   # stw stwu stb stbu sth sthu stfs(u) stfd(u) std(u)
STORES_X = {151, 183, 215, 247, 407, 439, 663, 695, 727, 759, 149, 181, 918, 662, 150, 214, 231, 487, 135, 167, 199}
def defines(w):
    """Registers an instruction may write (conservative); stores, compares and nops write none
    except the base register of update forms."""
    op = w >> 26; rd, ra = (w >> 21) & 31, (w >> 16) & 31
    if op in (10, 11) or w == 0x60000000: return ()
    if op in STORES_D: return (ra,) if op in (37, 39, 45, 53, 55) or (op == 62 and w & 3 == 1) else ()
    if op == 31:
        xo = (w >> 1) & 0x3FF
        if xo in (0, 32): return ()                                        # cmpw / cmplw
        if xo in STORES_X: return (ra,) if xo in (183, 247, 439, 695, 759, 181) else ()
    if op in (48, 49, 50, 51, 4, 63, 59): return () if op in (4, 63, 59) else (ra,) if op in (49, 51) else ()  # fp / vector
    return (rd, ra)

def copies_of(ri, k):
    """Registers holding a copy (mr) of ri made in the straight-line code before W[k]."""
    regs = {ri}
    for j in range(k - 1, k - 32, -1):
        w = W[j]; op = w >> 26
        if op in (16, 18, 19) or w == 0: break
        if op == 31 and (w >> 1) & 0x3FF == 444 and (w >> 21) & 31 == (w >> 11) & 31:     # mr ra, rs
            ra, rs = (w >> 16) & 31, (w >> 21) & 31
            if ra in regs or rs in regs: regs |= {ra, rs}
    return regs

def bound_check(i):
    """Walk back from the bctr at W[i] through straight-line code to the conditional branch
    (bc, or a conditional return bclr) that leaves for the default case, then on to the
    `cmplwi crN, rI, imm` it tests; the compiler may schedule other instructions between
    them. Returns (index reg, case count, default target or 0 for a return, first instruction
    to interpret) or None."""
    j = i - 1
    while j > i - 24:
        w = W[j]; op = w >> 26
        cond_return = op == 19 and (w >> 1) & 0x3FF == 16 and (w >> 21) & 0x14 != 0x14
        if op == 16 or cond_return:
            break
        if op in (18, 19) or w == 0: return None                                         # other branch / padding
        j -= 1
    else:
        return None
    bo, bi = (w >> 21) & 31, (w >> 16) & 31
    target = 0 if cond_return else (BASE + 4 * j + s16(w & 0xFFFC)) & 0xFFFFFFFF
    for k in range(j - 1, j - 10, -1):
        c = W[k]; op = c >> 26
        if op in (16, 18, 19) or c == 0: return None
        if op in (10, 11) and (c >> 23) & 7 == bi >> 2:                                 # a compare to crN
            if op != 10 or (c >> 21) & 1: return None                                     # must be cmplwi
            ri, imm = (c >> 16) & 31, c & 0xFFFF
            if bo & 0x1C == 0x0C and bi & 3 == 1: count = imm + 1                         # bgt: default if > imm
            elif bo & 0x1C == 0x04 and bi & 3 == 0: count = imm                           # bge: default unless < imm
            else: return None
            return ri, count, target, k + 1
    return None

def inline_table(i):
    """`lis r12,hi; rlwinm r0,rI,2,0,29; addi r12,r12,lo; lwzx r0,r12,r0; mtctr r0; bctr`
    whose table starts right after the bctr (switches inside loops, bound checked in another
    block): the table runs until a word is not a nearby, aligned code address."""
    w5, w4, w3, w2 = W[i - 5], W[i - 4], W[i - 3], W[i - 2]
    if not (w5 >> 26 == 15 and w4 >> 26 == 21 and w3 >> 26 == 14 and w2 >> 26 == 31 and (w2 >> 1) & 0x3FF == 23):
        return None
    if (w4 >> 11) & 31 != 2 or (w4 >> 6) & 31 != 0 or (w4 >> 1) & 31 != 29: return None
    table = (((w5 & 0xFFFF) << 16) + s16(w3 & 0xFFFF)) & 0xFFFFFFFF
    bctr = BASE + 4 * i
    if table != bctr + 4: return None
    labels, k = [], i + 1
    while k < len(W) and W[k] % 4 == 0 and abs(W[k] - bctr) < 0x10000 and W[k] != bctr + 4 * (k - i):
        labels.append(W[k]); k += 1
    return (bctr, (w4 >> 21) & 31, 0, labels) if len(labels) >= 2 else None

tables, skipped, calls = [], {}, 0
for i, w in enumerate(W):
    if w != BCTR: continue
    bc = bound_check(i)
    if not bc:
        t = inline_table(i)
        if t: tables.append(t)
        else: calls += 1
        continue
    ri, count, default, start = bc
    if not 0 < count <= 4096: skipped['bad count'] = skipped.get('bad count', 0) + 1; continue
    labels = []
    try:
        for case in range(count):
            R = {r: case for r in copies_of(ri, start - 1)}
            for k in range(start, i):
                if W[k] >> 26 in (16, 19): continue                                    # the default-case branch
                try: step(W[k], R)
                except Unknown:
                    # an instruction we cannot model is fine unless what it defines feeds ctr:
                    # forget what it may define and carry on
                    for r in defines(W[k]): R.pop(r, None)
            if 'ctr' not in R or R.get(ri) != case: raise Unknown
            labels.append(R['ctr'])
    except (Unknown, ValueError):
        skipped['unresolved'] = skipped.get('unresolved', 0) + 1; continue
    tables.append((BASE + 4 * i, ri, default, labels))

# Function bounds: XenonRecomp takes them from .pdata, and for functions without an entry
# (found only as call targets) from a quick scan that does not follow jump tables. A switch
# whose cases leave its .pdata entry, or that has none, gets explicit bounds: from its
# Ghidra function start to the next Ghidra function start (or merged .pdata entries).
e = int.from_bytes(img[0x3C:0x40], 'little'); nsec = int.from_bytes(img[e + 6:e + 8], 'little')
opt = int.from_bytes(img[e + 20:e + 22], 'little')
pdata = []
for k in range(nsec):
    o = e + 24 + opt + 40 * k
    if img[o:o + 8].rstrip(b'\0') == b'.pdata':
        size, rva = struct.unpack_from('<II', img, o + 8)
        for q in range(rva, rva + size, 8):
            begin, data = struct.unpack_from('>II', img, q)
            if begin: pdata.append((begin, begin + ((data >> 8) & 0x3FFFFF) * 4))
pdata.sort()
import bisect
starts = [b for b, _ in pdata]
merged = {}
for base, ri, default, labels in tables:
    k = bisect.bisect_right(starts, base) - 1
    if k < 0 or pdata[k][1] <= base:                   # no .pdata entry covers the bctr
        g = bisect.bisect_right(fn_starts, base) - 1
        lo, hi = fn_starts[g], fn_starts[g + 1] if g + 1 < len(fn_starts) else max(labels) + 4
        if max(labels) < hi and min(labels) >= lo: merged[lo] = max(merged.get(lo, 0), hi)
        else: skipped['no bounds'] = skipped.get('no bounds', 0) + 1
        continue
    lo, hi = pdata[k]
    top = max(labels + [base])
    while top >= hi and k + 1 < len(pdata) and pdata[k + 1][0] <= top:
        k += 1; hi = max(hi, pdata[k][1])
    if hi > pdata[bisect.bisect_right(starts, base) - 1][1]:
        merged[lo] = max(merged.get(lo, 0), hi)

with open(out_path, 'w') as f:
    f.write('# Generated by tools/recomp/switch_tables.py\n\n')
    for base, ri, default, labels in tables:
        f.write(f'[[switch]]\nbase = 0x{base:X}\nr = {ri}\ndefault = 0x{default:X}\nlabels = [\n')
        f.write(''.join(f'    0x{l:X},\n' for l in labels) + ']\n\n')
print('functions = [')
for lo, hi in sorted(merged.items()): print(f'    {{ address = 0x{lo:X}, size = 0x{hi - lo:X} }},')
print(']')
print(f'# switch tables: {len(tables)} ({sum(len(t[3]) for t in tables)} cases); '
      f'indirect calls: {calls}; skipped: {skipped}; split functions merged: {len(merged)}', file=sys.stderr)
