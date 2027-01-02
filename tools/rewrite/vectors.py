"""Takes the console's vector instructions apart where they only move numbers around: a vector register becomes four
whole-number registers of its own (numbered from FIRST_REGISTER on, which no real one is), and every instruction one for
each of its four words. Arithmetic works on the words too, by instructions that only exist here (`vwadd`, `vwsub`, `vwmul`,
`vwdiv`, `vwsqrt`, `vwint`, `vweq`: words that hold the bits of numbers). What is not known is left as it is: translate.py says so."""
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


def each(target, make):
    """the same for each word, the old words of the target being read until all are made"""
    return [l for i in range(4) for l in make(i, f'r{SPARE + i}')] + [f'mr {word(target, i)},r{SPARE + i}' for i in range(4)]


def dot(target, x, y, words):
    """the sum of products in the order the console's translation adds them: the last two words first"""
    p = [f'r{SPARE + i}' for i in range(4)]
    out = [f'vwmul {p[i]},{word(x, i)},{word(y, i)}' for i in range(words)]
    out += [f'vwadd {p[2]},{p[3]},{p[2]}'] if words == 4 else []
    out += [f'vwadd {p[0]},{p[1]},{p[0]}', f'vwadd {p[2]},{p[2]},{p[0]}']
    return out + [f'mr {word(target, i)},{p[2]}' for i in range(4)]


def straight(lines):
    """what a function without jumps and without a frame does, to be written where it is called, or None"""
    return lines[:-1] if lines[-1] == 'blr' and not any(re.match(r'b|L |stwu r1|mtlr', l) for l in lines[:-1]) else None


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
        if op == 'stvrx' and any(l.startswith('stvlx') and l.split(' ')[1].split(',')[0].split('128')[-1] == d for l in lines): continue          # the other half of a store that may be at any address
        if op == 'stvlx' and any(l.startswith('stvrx') and l.split(' ')[1].split(',')[0] == d for l in lines): op = 'stvx'
        if op in ('lvx', 'stvx', 'lvlx'):                      # (lvlx: only the first word is used where it is loaded from an odd place)
            base = args[2]
            if args[1] != 'r0': out.append(f'add r{ADDRESS},{args[1]},{args[2]}'); base = f'r{ADDRESS}'
            out += [f'{"stw" if op == "stvx" else "lwz"} {word(d, i)},{4 * i}({base})' for i in range(4)]
        elif op == 'vspltisw': out += [l for i in range(4) for l in constant(word(d, i), int(args[1]) & 0xFFFFFFFF)]
        elif op == 'vupkd3d' and args[2] == '4' and known.get(args[1]) == 0:          # two halves of 0 unpacked: (3, 3, 0, 1)
            out += [l for i, n in enumerate((3.0, 3.0, 0.0, 1.0)) for l in constant(word(d, i), number(n))]
        elif op == 'vupkd3d' and args[2] == '4':               # two halves of a word, each 3.0 and that many of the smallest steps more, then 0 and 1
            last = word(args[1], 3)
            out += [f'srawi r{SPARE},{last},16', f'extsh r{SPARE + 1},{last}'] + constant(f'r{ADDRESS}', number(3.0)) + [f'add {word(d, i)},r{ADDRESS},r{SPARE + i}' for i in range(2)]
            out += constant(word(d, 2), 0) + constant(word(d, 3), number(1.0))
        elif op == 'vcsxwfp' and args[1] in known: out += [l for i in range(4) for l in constant(word(d, i), number(known[args[1]] / (1 << int(args[2]))))]
        elif op == 'vpermwi': out += moved(d, [word(args[1], int(args[2]) >> (6 - 2 * i) & 3) for i in range(4)])
        elif op == 'vor' and args[1] == args[2]: out += moved(d, [word(args[1], i) for i in range(4)])
        elif op == 'vsldoi' and int(args[3]) % 4 == 0: out += moved(d, [word(args[1 if i + int(args[3]) // 4 < 4 else 2], (i + int(args[3]) // 4) % 4) for i in range(4)])
        elif op == 'vrlimi': out += moved(d, [word(args[1], (i + int(args[3])) % 4) if int(args[2]) & 8 >> i else word(d, i) for i in range(4)])
        elif op in ('vmulfp', 'vaddfp', 'vsubfp'): out += each(d, lambda i, t: [f'vw{op[1:4]} {t},{word(args[1], i)},{word(args[2], i)}'])
        elif op in ('vmaddfp', 'vmaddcfp', 'vnmsubfp'):          # a * b + c, or -(a * b - c)
            out += each(d, lambda i, t: [f'vwmul {t},{word(args[1], i)},{word(args[2], i)}', f'vw{"sub" if op == "vnmsubfp" else "add"} {t},{t},{word(args[3], i)}'] + ([f'xoris {t},{t},32768'] if op == 'vnmsubfp' else []))
        elif op in ('vmsum3fp', 'vmsum4fp'): out += dot(d, args[1], args[2], int(op[5]))
        elif op in ('vrefp', 'vrsqrtefp'):
            out += constant(f'r{ADDRESS}', number(1.0))
            out += each(d, lambda i, t: ([f'vwsqrt {t},{word(args[1], i)}'] if op == 'vrsqrtefp' else [f'mr {t},{word(args[1], i)}']) + [f'vwdiv {t},r{ADDRESS},{t}'])
        elif op == 'vcmpeqfp': out += each(d, lambda i, t: [f'vweq {t},{word(args[1], i)},{word(args[2], i)}'])
        elif op == 'vsel': out += each(d, lambda i, t: [f'andc {t},{word(args[1], i)},{word(args[3], i)}', f'and r{ADDRESS},{word(args[2], i)},{word(args[3], i)}', f'or {t},{t},r{ADDRESS}'])
        elif op == 'vxor': out += each(d, lambda i, t: [f'xor {t},{word(args[1], i)},{word(args[2], i)}'])
        elif op == 'vslw' and args[1] == args[2] and known.get(args[1]) == -1: out += [l for i in range(4) for l in constant(word(d, i), 0x80000000)]
        elif op == 'vspltw': out += moved(d, [word(args[1], int(args[2]))] * 4)
        elif op == 'vmrghw': out += moved(d, [word(args[1], 0), word(args[2], 0), word(args[1], 1), word(args[2], 1)])
        elif op == 'vmrglw': out += moved(d, [word(args[1], 2), word(args[2], 2), word(args[1], 3), word(args[2], 3)])
        elif op in ('vupkhsb', 'vupklsb') and args[2] == 'v96':  # (with v96: halves of words, not bytes)
            first = 0 if op == 'vupkhsb' else 2
            out += each(d, lambda i, t: [f'{"extsh" if i % 2 else "srawi"} {t},{word(args[1], first + i // 2)}' + ('' if i % 2 else ',16')])
        elif op == 'vcsxwfp': out += each(d, lambda i, t: [f'vwint {t},{word(args[1], i)},{args[2]}'])
        else: return lines
        if op != 'stvx': splat.pop(d, None)
        if op == 'vspltisw': splat[d] = int(args[1])
        if op == 'vor' and args[1] in known: splat[d] = known[args[1]]
    return out
