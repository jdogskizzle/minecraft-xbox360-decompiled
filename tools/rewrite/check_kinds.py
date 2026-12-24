#!/usr/bin/env python3
"""Do the declared types of the game's functions fit the registers their code uses?

    check_kinds.py [FOLDER...]      folders below work/game/src; all without one

A whole number travels in r3 and up, a floating point one in f1 and up. A `constexpr mcx::Function<address, double(uint32_t, double)>` whose
function reads r4, or gives its result in r3, hands over or takes something else than what is there. Prints every such declaration.
"""
import glob, os, re, sys
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'analysis')]
from check_arguments import GAME, addresses

FLOATS = ('double', 'float')


def registers(parameters):
    """the registers a list of parameter types is passed in"""
    out, floats = set(), 0
    for i, kind in enumerate(parameters):
        if kind in FLOATS: floats += 1; out.add(f'f{floats}')
        elif i < 8: out.add(f'r{i + 3}')
    return out


def main():
    from machine import Machine
    machine, known, found = Machine(), addresses(), 0
    for path in sorted(p for f in sys.argv[1:] or [''] for p in glob.glob(os.path.join(GAME, 'src', f, '**', '*.cpp'), recursive=True)):
        text = open(path).read()
        for m in re.finditer(r'constexpr mcx::(?:GameCall|Function)<\s*(addr::[\w:]+|0x[0-9A-Fa-f]{8}),\s*([^(]*?)\s*\(([^)]*)\)>\s*(\w+)\{\};', text):
            address = known.get(m[1]) if m[1].startswith('addr') else int(m[1], 16)
            takes, gives = machine.takes.get(address), machine.gives.get(address)
            if takes is None: continue
            parameters = [p.strip() for p in m[3].split(',') if p.strip()]
            missing = sorted(r for r in takes if r not in registers(parameters) and r[0] in 'rf' and r[1:].isdigit())
            wrong = []
            if missing: wrong.append('reads ' + ' '.join(missing))
            used = re.search(rf'(?:=|\?|:|return|\(|,|\)|[-+*/<>&|!]) ?{m[4]}\(', text)
            if used and gives and m[2] != 'void':
                if m[2] in FLOATS and 'f1' not in gives: wrong.append('result is no floating point number')
                if m[2] not in FLOATS and gives == {'f1'}: wrong.append('result is a floating point number')
            if wrong:
                found += 1
                print(f'{os.path.relpath(path, GAME)}:{text.count(chr(10), 0, m.start()) + 1}: {address:08X} {m[2]}({m[3]}) {m[4]}: {"; ".join(wrong)}')
    print(found, 'declarations do not fit')


if __name__ == '__main__': main()
