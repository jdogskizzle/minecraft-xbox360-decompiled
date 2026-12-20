#!/usr/bin/env python3
"""Prepares the placeholder names in work/game for a person or a local model to name, and applies what they answer.

    naming_batches.py make [--size N]     writes work/naming/batch_NNN.md: for each field still called `unknown_0x..`, the
                                          code that uses it, the fields of its class that are named, and the Java field
                                          names that class's methods mention; and work/naming/README.md with the task
    naming_batches.py apply [files]       checks answers_NNN.tsv (class, offset, name, confidence) and adds the good ones
                                          to symbols/tu75_field_overrides.tsv; then run tools/rewrite/tidy.py

A name is accepted when it is a plain camelCase identifier, not generic or a placeholder, and not used twice for different
offsets in one class. Everything the model says is a proposal: it is applied only after these checks, and only the
answers marked high or medium confidence."""
import collections, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import ROOT, WORK, hierarchy
from tidy_addresses import GAME
from tidy_slots import chain_of
import tidy_fields

OUT = os.path.join(WORK, 'naming')
UNKNOWN = re.compile(r'field::(\w+)::unknown_0x([0-9A-Fa-f]+)')
GENERIC = {'value', 'data', 'field', 'unknown', 'temp', 'tmp', 'flag', 'flags', 'count', 'number', 'object', 'thing', 'item',
           'result', 'state', 'info', 'var', 'member', 'offset', 'pointer', 'ptr', 'index', 'size'}
README = """# Naming fields

Each batch file lists fields of the game's objects that have no name yet. For each one you get the class, the byte
offset, the lines of code that use it (`field::Class::unknown_0x..` is the field), the fields of that class and its bases
that are already named, and the field names the Java version of the class mentions (a good source of the real name).

Write your answers to `answers_NNN.tsv` (NNN = the batch number), one line per field you are reasonably sure of, tab
separated:

    Class<TAB>0xOFFSET<TAB>fieldName<TAB>confidence

- `confidence` is `high` (the code or a Java name makes it clear), `medium` or `low`. Only high and medium are used.
- `fieldName` is camelCase like a Java field (`knockback`, `ownerUuid`, `ticksExisted`), no `unknown`, no type words.
- Skip a field you cannot tell. A wrong name is worse than a missing one.
- Read the lines: what type is it (a pointer to an object, a counter, a flag, a position)? what does the code do with it?
"""


def java_vocabulary(cls, bases):
    path = os.path.join(WORK, 'java_facts_1.14.4.json')
    facts = json.load(open(path))
    words = collections.Counter()
    for c in chain_of(cls, bases):
        for method in facts.get(c, {}).get('methods', []):
            for ref in method['refs']:
                if '.' in ref:
                    owner, field = ref.split('.', 1)
                    if owner == c and field.isalpha() and not field.isupper() and len(field) > 2: words[field] += 1
    return [w for w, _ in words.most_common(40)]


def collect():
    items = collections.defaultdict(list)
    for root, _, files in os.walk(os.path.join(GAME, 'src')):
        for f in files:
            if not f.endswith('.cpp'): continue
            path = os.path.join(root, f)
            lines = open(path, errors='replace').read().split('\n')
            for i, line in enumerate(lines):
                for m in UNKNOWN.finditer(line):
                    items[(m.group(1), int(m.group(2), 16))].append((os.path.relpath(path, GAME), i, lines))
    return items


def make(size):
    bases = hierarchy()
    names = tidy_fields.load_names()
    items = collect()
    os.makedirs(OUT, exist_ok=True)
    open(os.path.join(OUT, 'README.md'), 'w').write(README)
    ordered = sorted(items, key=lambda k: -len(items[k]))
    vocab = {}
    batches = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    for n, batch in enumerate(batches, 1):
        text = [f'# Batch {n}: {len(batch)} fields. Answer in answers_{n:03d}.tsv (see README.md).\n']
        for cls, offset in batch:
            chain = chain_of(cls, bases)
            if cls not in vocab: vocab[cls] = java_vocabulary(cls, bases)
            near = sorted((o, nm) for (c, o), nm in names.items() if c in chain)
            known = ', '.join(f'0x{o:X} {nm}' for o, nm in near[:60])
            text.append(f'\n## {cls} 0x{offset:X}  ({len(items[(cls, offset)])} uses)\n')
            text.append(f'Class chain: {" -> ".join(chain)}\n')
            if known: text.append(f'Named fields: {known}\n')
            if vocab[cls]: text.append(f'Java field names mentioned by this class: {", ".join(vocab[cls])}\n')
            seen = set()
            shown = 0
            for relative, i, lines in items[(cls, offset)]:
                key = lines[i].strip()
                if key in seen: continue
                seen.add(key)
                text.append(f'```\n// {relative}\n' + '\n'.join(l[:170] for l in lines[max(0, i - 2):i + 3]) + '\n```\n')
                shown += 1
                if shown >= 6: break
        open(os.path.join(OUT, f'batch_{n:03d}.md'), 'w').write(''.join(text))
    print(f'{len(ordered)} fields in {len(batches)} batches -> {OUT}')


def apply(paths):
    overrides = os.path.join(ROOT, 'symbols', 'tu75_field_overrides.tsv')
    existing = set()
    taken = collections.defaultdict(dict)
    for line in open(overrides):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and not line.startswith('#'):
            existing.add((p[0], int(p[1], 0))); taken[p[0]][p[2]] = int(p[1], 0)
    for (c, o), nm in tidy_fields.load_names().items(): taken[c].setdefault(nm, o)
    accepted = rejected = 0
    with open(overrides, 'a') as out:
        for path in paths:
            for line in open(path, errors='replace'):
                p = line.rstrip('\n').split('\t')
                if len(p) < 4: continue
                cls, off, name, confidence = p[0].strip(), p[1].strip(), p[2].strip(), p[3].strip().lower()
                try: offset = int(off, 0)
                except ValueError: rejected += 1; continue
                ok = (confidence in ('high', 'medium') and re.fullmatch(r'[a-z][A-Za-z0-9]{2,40}', name)
                      and name.lower() not in GENERIC and not name.startswith('unknown') and (cls, offset) not in existing
                      and taken[cls].get(name, offset) == offset)
                if not ok: rejected += 1; continue
                out.write(f'{cls}\t0x{offset:X}\t{name}\n'); existing.add((cls, offset)); taken[cls][name] = offset; accepted += 1
    print(f'{accepted} names added to symbols/tu75_field_overrides.tsv, {rejected} answers not used')


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[:1] == ['make']:
        make(int(args[args.index('--size') + 1]) if '--size' in args else 10)
    elif args[:1] == ['apply']:
        apply(args[1:] or [os.path.join(OUT, f) for f in sorted(os.listdir(OUT)) if f.startswith('answers_')])
    else:
        print(__doc__)
