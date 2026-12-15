#!/usr/bin/env python3
"""Prepare the functions a matcher run could not settle (or that test it) for model reading.

Writes work/naming/<family>/batch_NN.txt: per unit, its implementations with strings in place of
their addresses and unverified names removed, and the Java methods it might be. The answer key
(names already trusted, alignment claims, matcher results) goes to key.json, which readers are
not given.

    batches.py FAMILY [batch size in characters]"""
import collections, json, os, random, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
import match
from java_methods import load_mappings, PRIM
from decomp import WORK, functions, string_at, library

NOTE = re.compile(r'/\* WARNING[^*]*\*/\n?', re.S)
DECLARATION = re.compile(r'^  (?:undefined\d?|u?int|char|bool|float|double|longlong|ulonglong|short|byte|void \*|\w+ \*+) ?\**\w+(?: \[\d+\])?;\n', re.M)


def tidy(text, hidden):
    text = NOTE.sub('', text)
    text = DECLARATION.sub('', text)

    def literal(m):
        s = string_at(int(m.group(1), 16))
        return f'"{s}"' if s else m.group(0)
    text = re.sub(r'0xffffffff(82[0-9a-f]{6})', literal, text)
    # names under test or never verified, wherever they are called
    text = re.sub(r'\b(vtbl->|::)(\w+)', lambda m: m.group(1) + 'unnamedMethod' if m.group(2) in hidden else m.group(0), text)
    return re.sub(r'\n{2,}', '\n', text).strip()


def java_types():
    """obfuscated type descriptor -> readable name"""
    base = os.path.join(match.ROOT, 'third_party', 'java', '1.14.4', 'client.txt')
    classes, _ = load_mappings(base)
    primitive = {v: k for k, v in PRIM.items()}

    def readable(d):
        dims = len(d) - len(d.lstrip('['))
        d = d.lstrip('[')
        name = primitive.get(d) or classes.get(d[1:-1].replace('/', '.'), d[1:-1]).split('.')[-1].split('/')[-1]
        return name + '[]' * dims
    return readable


def loose(root, limit):
    """The loose functions tracing placed in the family (work/trace/owners.tsv): loose_NN.txt."""
    readable = java_types()
    java = match.Java()
    claims = match.load(root, False)[4]
    hidden = set(claims.values())
    owners = {}
    for line in open(os.path.join(WORK, 'trace', 'owners.tsv')):
        address, name, owner, calls, classes = line.rstrip('\n').split('\t')
        owners[address] = (owner, int(classes))
    out = os.path.join(WORK, 'naming', root)
    os.makedirs(out, exist_ok=True)
    batch, size, number, count = [], 0, 0, 0

    def flush():
        nonlocal batch, size, number
        if batch:
            number += 1
            open(os.path.join(out, f'loose_{number:02}.txt'), 'w').write('\n'.join(batch))
        batch, size = [], 0

    for name, address, text in sorted(functions(), key=lambda f: (owners.get(f[1], ('', 0))[0], f[1])):
        if address not in owners or library(address):
            continue
        owner = owners[address][0]
        jc = match.java_name(owner)
        methods = java.classes.get(jc, {}).get('methods', [])
        names = sorted({f'{m["name"]}({",".join(readable(a) for a in m["args"])})' for m in methods
                        if not m['name'].startswith(('<', 'lambda$', 'access$'))})
        entry = (f'=== {address}: loose function, seen at run time working on {owner} objects\n'
                 f'{tidy(text, hidden)[:4000]}\ncandidates (Java {jc}): {" ".join(names[:150])}\n')
        count += 1
        if size + len(entry) > limit:
            flush()
        batch.append(entry)
        size += len(entry)
    flush()
    print(f'{count} loose functions in {number} batches -> {out}')


def hinted(name, count, limit):
    """Small loose functions with context: the run-time class if tracing saw one, and the named
    functions that call them (work/callgraph.json). Writes work/naming/<name>/loose_NN.txt."""
    auto = re.compile(r'(^|::)(vfunc_(off[0-9a-f]+_)?\d+|Function_[0-9A-Fa-f]+(_\d+)?|FUN_[0-9a-f]+|thunk_\w+)$')
    callers = json.load(open(os.path.join(WORK, 'callgraph.json')))
    owners = {}
    if os.path.exists(os.path.join(WORK, 'trace', 'owners.tsv')):
        for line in open(os.path.join(WORK, 'trace', 'owners.tsv')):
            p = line.rstrip('\n').split('\t')
            owners[p[0].lower()] = p[2]
    names, bodies = {}, {}
    candidates = []
    for fname, address, text in functions():
        names[address.lower()] = fname
        if auto.search(fname) and '::' not in fname and not library(address) and len(text) < 1500 and 'thunk_' not in fname:
            bodies[address.lower()] = text
    for address, text in bodies.items():
        known = collections.Counter(names[c].rsplit('::', 1)[0] if '::' in names[c] else names[c]
                                    for c in callers.get(address, []) if c in names and not auto.search(names[c]) and not library(c))
        if not known and address not in owners:
            continue
        top = known.most_common(1)[0][0] if known else owners[address]
        candidates.append((top, address, text, known))
    candidates.sort(key=lambda c: (c[0], c[1]))
    # cheapest first within the limit: tiny bodies, then the rest, by length
    # a mix: the larger of the tiny ones (bare getters say little) and the shortest mid-sized
    tiny = sorted((c for c in candidates if len(c[2]) < 300), key=lambda c: -len(c[2]))[:count * 4 // 9]
    mid = sorted((c for c in candidates if len(c[2]) >= 300), key=lambda c: len(c[2]))[:count - len(tiny)]
    chosen = tiny + mid
    chosen.sort(key=lambda c: (c[0], c[1]))
    out = os.path.join(WORK, 'naming', name)
    os.makedirs(os.path.join(out, 'out'), exist_ok=True)
    for old in os.listdir(out):
        if old.startswith('loose_'):
            os.remove(os.path.join(out, old))
    batch, size, number = [], 0, 0

    def flush():
        nonlocal batch, size, number
        if batch:
            number += 1
            open(os.path.join(out, f'loose_{number:02}.txt'), 'w').write('\n'.join(batch))
        batch, size = [], 0

    for top, address, text, known in chosen:
        owner = owners.get(address)
        head = f'=== {address}: loose function' + (f', seen at run time working on {owner} objects' if owner else '')
        called_by = '; '.join(f'{k} x{n}' for k, n in known.most_common(5)) or 'no named caller'
        entry = f'{head}\ncalled by: {called_by}\n{tidy(text, set())[:2500]}\n'
        if size + len(entry) > limit:
            flush()
        batch.append(entry)
        size += len(entry)
    flush()
    json.dump({}, open(os.path.join(out, 'key.json'), 'w'))
    print(f'{len(chosen)} loose functions of {len(candidates)} with context ({sum(1 for c in chosen if c[1] in owners)} with a traced class) '
          f'in {number} batches -> {out}; {sum(len(c[2]) for c in chosen)} characters')


def main():
    if '--hinted' in sys.argv:
        return hinted(sys.argv[1], int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else 1700, 60000)
    if '--loose' in sys.argv:
        return loose(sys.argv[1], 60000)
    root = sys.argv[1]
    readable = java_types()
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 60000
    units, java, h, truth, claims = match.load(root, False)
    test_units, _, _, test_truth, _ = match.load(root, True)
    accepted = match.match(units, java, None)
    pool = match.candidates(java, units)

    hidden = set(claims.values()) | {truth[k] for k in truth if k[0] == 'slot'}
    wanted = {}                 # (class, address) -> (unit key)
    send = []
    # a few units whose names are already trusted are read too, to measure the readers
    tests = sorted((k for k in units if k[0] == 'slot' and k in truth), key=str)
    tests = set(random.Random(1).sample(tests, min(25, len(tests))))
    for key, unit in units.items():
        tested = key in tests
        if (unit['name'] or (key in truth and key[0] == 'slot')) and not tested:
            continue
        send.append(key)
        for c, a in unit['address'].items():
            wanted[c, a] = key
    bodies = {}
    for name, address, text in functions():
        if '::' in name:
            k = wanted.get((name.rsplit('::', 1)[0], address))
            if k:
                bodies.setdefault(k, {})[name.rsplit('::', 1)[0]] = (address, text)

    out = os.path.join(WORK, 'naming', root)
    os.makedirs(out, exist_ok=True)
    send = sorted((k for k in send if k in bodies), key=lambda k: (units[k]['class'], str(k)))
    batch, size, number, key_rows = [], 0, 0, {}

    def flush():
        nonlocal batch, size, number
        if batch:
            number += 1
            open(os.path.join(out, f'batch_{number:02}.txt'), 'w').write('\n'.join(batch))
        batch, size = [], 0

    for n, k in enumerate(send):
        unit = units[k]
        uid = f'U{n:04}'
        impls = bodies[k]
        where = f'virtual slot {k[2]}' if k[0] == 'slot' else f'function at {k[2]}'
        head = f'=== {uid}: {unit["class"]}, {where}; defined by {len(impls)} class(es): {", ".join(sorted(impls)[:12])}'
        # the introducing class first, then the shortest real implementations
        order = sorted(impls, key=lambda c: (c != unit['class'], len(impls[c][1]) < 160, len(impls[c][1])))
        parts = [head]
        for c in order[:3]:
            body = tidy(impls[c][1], hidden)
            body = re.sub(r'^.*?(?=\S)', '', body, count=1)
            body = re.sub(r'\b' + re.escape(c) + r'::\w+\(', f'{c}::THIS_METHOD(', body, count=1)
            parts.append(f'--- {c}\n{body[:4000]}')
        names = sorted({f'{m["name"]}({",".join(readable(a) for a in m["args"])})' for m in pool[unit['class'], unit['kind']]})
        parts.append('candidates (Java ' + match.java_name(unit['class']) + '): ' + ' '.join(names[:200]))
        text = '\n'.join(parts) + '\n'
        if size + len(text) > limit:
            flush()
        batch.append(text)
        size += len(text)
        key_rows[uid] = {'key': list(k), 'truth': truth.get(k) if k in tests else None, 'claim': claims.get(k),
                         'matcher': accepted.get(k, [None])[0] if k not in truth else None,
                         'classes': sorted(impls)}
    flush()
    # the matcher's answers for the names under test, made without them
    test_accepted = match.match(test_units, java, set(test_truth))
    for uid, row in key_rows.items():
        if row['truth'] and tuple(row['key']) in test_accepted:
            row['matcher'] = test_accepted[tuple(row['key'])][0]
    json.dump(key_rows, open(os.path.join(out, 'key.json'), 'w'), indent=0)
    print(f'{len(key_rows)} units in {number} batches -> {out}; '
          f'{sum(1 for r in key_rows.values() if r["truth"])} with a trusted name, '
          f'{sum(1 for r in key_rows.values() if r["matcher"] and not r["truth"])} matcher answers to cross-check')


if __name__ == '__main__':
    main()
