"""Takes the console's vector instructions apart where they only move numbers around: a vector register becomes four
whole-number registers of its own (numbered from FIRST_REGISTER on, which no real one is), and every instruction one for
each of its four words. Arithmetic on vectors is left as it is: translate.py does not know it and says so."""
import re, struct

FIRST_REGISTER, SPARE, ADDRESS = 1000, 2000, 2010
VECTOR = re.compile(r'\bv\d')
SAVE_AND_RESTORE = range(0x82B95100, 0x82B95700)              # what keeps the vector registers of a caller


def word(v, i): return f'r{FIRST_REGISTER + 4 * int(v[1:]) + i}'


def constant(register, bits):
    """the instructions that put 32 bits into a register"""
    high, low = bits >> 16, bits & 0xFFFF
    if bits < 0x8000: return [f'li {register},{bits}']
    out = [f'lis {register},{high - 0x10000 if high & 0x8000 else high}']
    return out + ([f'ori {register},{register},{low}'] if low else [])


def number(value): return struct.unpack('>I', struct.pack('>f', value))[0]


def moved(target, sources):
    """a vector of four registers' words, any of which may be the target's own"""
    keep = [f'mr r{SPARE + i},{s}' for i, s in enumerate(sources)]
    return keep + [f'mr {word(target, i)},r{SPARE + i}' for i in range(4)]


def expand(lines):
    """the lines with every vector instruction taken apart, or the lines as they are when there is one that calculates"""
    if not any(VECTOR.search(l) for l in lines): return lines
    out, splat = [], {}                                       # splat: vector register -> the small number all its words are
    for line in lines:
        call = re.match(r'bl 0x(\w+)$', line)
        if call and int(call[1], 16) in SAVE_AND_RESTORE: continue
        if not VECTOR.search(line):
            if line.startswith('L '): splat = {}
            out.append(line); continue
        op, args = line.split(' ')[0].removesuffix('128'), line.split(' ')[1].split(',')
        d, known = args[0], dict(splat)
        if op in ('lvx', 'stvx', 'lvlx'):                      # (lvlx: only the first word is used where it is loaded from an odd place)
            base = args[2]
            if args[1] != 'r0': out.append(f'add r{ADDRESS},{args[1]},{args[2]}'); base = f'r{ADDRESS}'
            out += [f'{"stw" if op == "stvx" else "lwz"} {word(d, i)},{4 * i}({base})' for i in range(4)]
        elif op == 'vspltisw': out += [l for i in range(4) for l in constant(word(d, i), int(args[1]) & 0xFFFFFFFF)]
        elif op == 'vupkd3d' and args[2] == '4' and known.get(args[1]) == 0:          # two halves of 0 unpacked: (3, 3, 0, 1)
            out += [l for i, n in enumerate((3.0, 3.0, 0.0, 1.0)) for l in constant(word(d, i), number(n))]
        elif op == 'vcsxwfp' and args[1] in known: out += [l for i in range(4) for l in constant(word(d, i), number(known[args[1]] / (1 << int(args[2]))))]
        elif op == 'vpermwi': out += moved(d, [word(args[1], int(args[2]) >> (6 - 2 * i) & 3) for i in range(4)])
        elif op == 'vor' and args[1] == args[2]: out += moved(d, [word(args[1], i) for i in range(4)])
        elif op == 'vsldoi' and int(args[3]) % 4 == 0: out += moved(d, [word(args[1 if i + int(args[3]) // 4 < 4 else 2], (i + int(args[3]) // 4) % 4) for i in range(4)])
        elif op == 'vrlimi': out += moved(d, [word(args[1], (i + int(args[3])) % 4) if int(args[2]) & 8 >> i else word(d, i) for i in range(4)])
        else: return lines
        if op != 'stvx': splat.pop(d, None)
        if op == 'vspltisw': splat[d] = int(args[1])
        if op == 'vor' and args[1] in known: splat[d] = known[args[1]]
    return out
