#!/usr/bin/env python3
"""Prepares the placeholder names in work/game for a person or a local model to name, and applies what they answer.

    naming_batches.py make [--size N]     writes work/naming/batch_NNN.md: for each field still called `unknown_0x..`, the
                                          code that uses it, the fields of its class that are named, and the Java field
                                          names that class's methods mention; and work/naming/README.md with the task
    naming_batches.py make --variant B    the same questions in the opposite order and other wording (work/naming_b)
    naming_batches.py apply               a name is used when both runs answer it the same, with high or medium confidence,
                                          and it passes the checks; added to symbols/tu75_field_overrides.tsv. Then run tidy.py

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
ROUND = 'y' if '--round2' in sys.argv else 'x'
SINGLE = '--single' in sys.argv      # apply one run's answers (Claude's) instead of requiring two agreeing local-model runs
OUT_B = os.path.join(WORK, 'naming_b')      # the same questions asked in another order and wording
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
- Prefer a name from the Java list under the field when it fits: the real field is very often one of them.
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


def make(size, variant='A'):
    out_dir = {'A': OUT, 'B': OUT_B, 'X': os.path.join(WORK, 'naming_x'), 'Y': os.path.join(WORK, 'naming_y')}[variant]
    bases = hierarchy()
    names = tidy_fields.load_names()
    items = collect()
    os.makedirs(out_dir, exist_ok=True)
    open(os.path.join(out_dir, 'README.md'), 'w').write(README if variant == 'A' else README.replace('Read the lines:', 'First say to yourself what the Java class does with this field, then read the lines:'))
    ordered = sorted(items, key=lambda k: -len(items[k]))
    vocab = {}
    batches = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    if variant != 'A': batches = [b[::-1] for b in batches]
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
        open(os.path.join(out_dir, f'batch_{n:03d}.md'), 'w').write(''.join(text))
    print(f'{len(ordered)} fields in {len(batches)} batches -> {out_dir}')


def read_answers(directory):
    answers = {}
    if not os.path.isdir(directory): return answers
    for f in sorted(os.listdir(directory)):
        if not f.startswith('answers_'): continue
        for line in open(os.path.join(directory, f), errors='replace'):
            p = line.rstrip('\n').split('\t')
            if len(p) < 4: continue
            try: offset = int(p[1].strip(), 0)
            except ValueError: continue
            answers[(p[0].strip(), offset)] = (p[2].strip(), p[3].strip().lower())
    return answers


def apply():
    """a name is used when both runs (A and B) give it with high or medium confidence"""
    overrides = os.path.join(ROOT, 'symbols', 'tu75_field_overrides.tsv')
    existing = set()
    taken = collections.defaultdict(dict)
    for line in open(overrides):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and not line.startswith('#'):
            existing.add((p[0], int(p[1], 0))); taken[p[0]][p[2]] = int(p[1], 0)
    for (c, o), nm in tidy_fields.load_names().items(): taken[c].setdefault(nm, o)
    first, second = read_answers(OUT), read_answers(OUT_B)
    if SINGLE: first = second = read_answers(os.path.join(WORK, 'naming_' + ROUND))
    bases = hierarchy()
    accepted = rejected = 0
    with open(overrides, 'a') as out:
        for key in sorted(set(first) | set(second)):
            cls, offset = key
            if key in existing: continue
            if key not in first or key not in second: rejected += 1; continue
            (name, confidence), (name_b, confidence_b) = first[key], second[key]
            related = chain_of(cls, bases) + [c for c in taken if cls in chain_of(c, bases)]      # the class, its bases and its subclasses
            clash = any(taken[c].get(name, offset) != offset for c in related)                   # one name, two places in one object
            ok = (name == name_b and confidence in ('high', 'medium') and confidence_b in ('high', 'medium')
                  and re.fullmatch(r'[a-z][A-Za-z0-9]{2,40}', name) and name.lower() not in GENERIC and not name.startswith('unknown')
                  and not clash)
            if not ok: rejected += 1; continue
            out.write(f'{cls}\t0x{offset:X}\t{name}\n'); existing.add(key); taken[cls][name] = offset; accepted += 1
    print(f'{accepted} names added to symbols/tu75_field_overrides.tsv, {rejected} answers not used (the two runs disagreed or one skipped it)')


# ---- the game's data addresses (data::global::unnamed_<address>, data::rodata::unnamed_<address>) ----
DATA_UNKNOWN = re.compile(r'data::(global|rodata)::unnamed_([0-9A-F]{8})')
DATA_README = """# Naming the game's data

Each batch lists addresses in the game's own memory that the rewritten code uses and that have no name yet: global
variables (a counter, a pointer to a registry or a manager, a flag) and tables in the read-only data. For each you get the
code that uses it (`data::global::unnamed_82C6C4B0` is the address), what the image holds there, and the named data
right next to it (data is usually grouped: a registry's entries sit together).

Write answers to `answers_NNN.tsv`, one line per address you are reasonably sure of, tab separated:

    0xADDRESS<TAB>name<TAB>confidence

- `name` is camelCase and says what it is (`mobEffectCounter`, `nextEntityId`, `emptyItemStack`), no `unnamed`.
- `confidence` is high, medium or low; only high and medium are used. Skip an address you cannot tell.
"""


def make_data(size, variant='A'):
    import asm
    out_dir = os.path.join(WORK, {'A': 'naming_g', 'B': 'naming_gb', 'X': 'naming_gx', 'Y': 'naming_gy'}[variant])
    items = collections.defaultdict(list)
    for root, _, files in os.walk(os.path.join(GAME, 'src')):
        for f in files:
            if not f.endswith('.cpp'): continue
            path = os.path.join(root, f)
            lines = open(path, errors='replace').read().split('\n')
            for i, line in enumerate(lines):
                for m in DATA_UNKNOWN.finditer(line): items[m.group(2)].append((os.path.relpath(path, GAME), i, lines))
    named = {}
    header = os.path.join(GAME, 'headers', 'common', 'GameData.h')
    group = None
    for line in open(header):
        m = re.match(r'namespace (\w+) \{', line)
        if m: group = m.group(1)
        m = re.search(r'constexpr uint32_t (\w+) = 0x([0-9A-F]{8});', line)
        if m and group and not m.group(1).startswith('unnamed_'): named[int(m.group(2), 16)] = f'{group}::{m.group(1)}'
    os.makedirs(out_dir, exist_ok=True)
    open(os.path.join(out_dir, 'README.md'), 'w').write(DATA_README)
    ordered = sorted(items, key=lambda a: -len(items[a]))
    batches = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    if variant != 'A': batches = [b[::-1] for b in batches]
    for n, batch in enumerate(batches, 1):
        text = [f'# Batch {n}: {len(batch)} addresses. Answer in answers_{n:03d}.tsv (see README.md).\n']
        for address in batch:
            a = int(address, 16)
            held = asm.read(a, 'I', 4)
            near = [f'0x{o:X} {named[o]}' for o in sorted(named) if abs(o - a) <= 0x30][:10]
            text.append(f'\n## 0x{address}  ({len(items[address])} uses)\n')
            text.append(f'The image holds 0x{held:08X} here.\n' if held is not None else '')
            if near: text.append('Named data nearby: ' + ', '.join(near) + '\n')
            seen, shown = set(), 0
            for relative, i, lines in items[address]:
                key = lines[i].strip()
                if key in seen: continue
                seen.add(key)
                text.append(f'```\n// {relative}\n' + '\n'.join(l[:170] for l in lines[max(0, i - 2):i + 3]) + '\n```\n')
                shown += 1
                if shown >= 5: break
        open(os.path.join(out_dir, f'batch_{n:03d}.md'), 'w').write(''.join(text))
    print(f'{len(ordered)} data addresses in {len(batches)} batches -> {out_dir}')


def apply_data():
    overrides = os.path.join(ROOT, 'symbols', 'tu75_data_overrides.tsv')
    taken = set()
    existing = set()
    if os.path.exists(overrides):
        for line in open(overrides):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 2 and not line.startswith('#'): existing.add(p[0].upper().replace('0X', '')); taken.add(p[1])
    def read(directory):
        answers = {}
        if os.path.isdir(directory):
            for f in sorted(os.listdir(directory)):
                if not f.startswith('answers_'): continue
                for line in open(os.path.join(directory, f), errors='replace'):
                    p = line.rstrip('\n').split('\t')
                    if len(p) >= 3: answers[p[0].strip().upper().replace('0X', '')] = (p[1].strip(), p[2].strip().lower())
        return answers
    first, second = read(os.path.join(WORK, 'naming_g')), read(os.path.join(WORK, 'naming_gb'))
    if SINGLE: first = second = read(os.path.join(WORK, 'naming_g' + ROUND))
    accepted = rejected = 0
    new = not os.path.exists(overrides)
    with open(overrides, 'a') as out:
        if new: out.write('# Names for the game\'s data addresses (address, name), worked out by hand or by the local model with two agreeing runs.\n# Read by tools/rewrite/tidy_constants.py.\n')
        for address in sorted(set(first) | set(second)):
            if address in existing or address not in first or address not in second: rejected += 1; continue
            (name, c1), (name2, c2) = first[address], second[address]
            ok = (name == name2 and c1 in ('high', 'medium') and c2 in ('high', 'medium') and re.fullmatch(r'[a-z][A-Za-z0-9]{2,40}', name)
                  and name.lower() not in GENERIC and not name.startswith('unnamed') and name not in taken)
            if not ok: rejected += 1; continue
            out.write(f'{address}\t{name}\n'); taken.add(name); existing.add(address); accepted += 1
    print(f'{accepted} data names added to symbols/tu75_data_overrides.tsv, {rejected} answers not used')


# ---- virtual calls whose receiver's class the tools could not tell (slot::unnamed::slotN) ----
SLOT_UNKNOWN = re.compile(r'((?:mcx::)?vcall(?:ResultFirst)?<[^<>]*(?:<[^<>]*>[^<>]*)*>)\(\s*(.*?)\s*,\s*slot::unnamed::slot(\d+)')
SLOT_README = """# Naming virtual calls

A virtual call `mcx::vcall<R>(object, slot::unnamed::slotN, args)` runs the function at position N of the object's table of
virtual functions. The tools could not tell which class `object` is, so the slot has no name. Each item below is one
receiver expression and slot number, with the code around the calls. Say what kind of object the receiver is and what the
function does.

Write answers to `answers_NNN.tsv`, one line per item you are reasonably sure of, tab separated:

    ITEM<TAB>ClassName<TAB>methodName<TAB>confidence

- `ITEM` is the item's number from the batch (`## 12` -> 12). `ClassName` is the game's class of the receiver (Level,
  BlockState, DamageSource, Entity, ServerPlayer, Inventory, Item, Block, a goal ...). `methodName` is a camelCase Java-style
  method name (`getBlockState`, `hurt`, `isInWater`).
- confidence is high, medium or low; only high and medium are used. Skip an item you cannot tell.
"""
SITES = os.path.join(ROOT, 'symbols', 'tu75_slot_sites.tsv')


def slot_key(receiver):
    return re.sub(r'\d+', 'N', re.sub(r'^(?:mcx::)?object\((.*)\)$', r'\1', receiver.strip()))


def make_slots(size, variant='A'):
    out_dir = os.path.join(WORK, {'A': 'naming_s', 'B': 'naming_sb', 'X': 'naming_sx', 'Y': 'naming_sy'}[variant])
    groups = collections.defaultdict(list)
    for root, _, files in os.walk(os.path.join(GAME, 'src')):
        for f in files:
            if not f.endswith('.cpp'): continue
            path = os.path.join(root, f)
            lines = open(path, errors='replace').read().split('\n')
            for i, line in enumerate(lines):
                for m in SLOT_UNKNOWN.finditer(line):
                    groups[(slot_key(m.group(2)), int(m.group(3)))].append((os.path.relpath(path, GAME), i, lines))
    ordered = sorted(groups, key=lambda k: -len(groups[k]))
    os.makedirs(out_dir, exist_ok=True)
    open(os.path.join(out_dir, 'README.md'), 'w').write(SLOT_README)
    batches = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    index = {}
    for n, batch in enumerate(batches, 1):
        if variant != 'A': batch = batch[::-1]
        text = [f'# Batch {n}: {len(batch)} items. Answer in answers_{n:03d}.tsv (see README.md).\n']
        for key in batch:
            item = ordered.index(key) + 1
            index[item] = key
            text.append(f'\n## {item}  receiver `{key[0]}`, slot {key[1]}  ({len(groups[key])} calls)\n')
            seen, shown = set(), 0
            for relative, i, lines in groups[key]:
                if lines[i].strip() in seen: continue
                seen.add(lines[i].strip())
                text.append(f'```\n// {relative}\n' + '\n'.join(l[:170] for l in lines[max(0, i - 3):i + 3]) + '\n```\n')
                shown += 1
                if shown >= 4: break
        open(os.path.join(out_dir, f'batch_{n:03d}.md'), 'w').write(''.join(text))
    json.dump({str(k): list(v) for k, v in index.items()}, open(os.path.join(WORK, 'naming_slots_index.json'), 'w'))
    print(f'{len(ordered)} receiver/slot pairs in {len(batches)} batches -> {out_dir}')


def apply_slots():
    index = json.load(open(os.path.join(WORK, 'naming_slots_index.json')))
    def read(directory):
        answers = {}
        if os.path.isdir(directory):
            for f in sorted(os.listdir(directory)):
                if not f.startswith('answers_'): continue
                for line in open(os.path.join(directory, f), errors='replace'):
                    p = line.rstrip('\n').split('\t')
                    if len(p) >= 4 and p[0].strip().isdigit(): answers[p[0].strip()] = (p[1].strip(), p[2].strip(), p[3].strip().lower())
        return answers
    first, second = read(os.path.join(WORK, 'naming_s')), read(os.path.join(WORK, 'naming_sb'))
    if SINGLE: first = second = read(os.path.join(WORK, 'naming_s' + ROUND))
    known = set()
    if os.path.exists(SITES):
        for line in open(SITES):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 4 and not line.startswith('#'): known.add((p[0], p[1]))
    new = not os.path.exists(SITES)
    accepted = rejected = 0
    with open(SITES, 'a') as out:
        if new: out.write('# What a virtual call is, where the receiver\'s class was not clear (receiver, slot, class, name): from the local model, two agreeing runs.\n# Read by tools/rewrite/tidy_slots.py.\n')
        for item in sorted(set(first) & set(second), key=int):
            (c1, n1, k1), (c2, n2, k2) = first[item], second[item]
            receiver, slot = index[item]
            ok = (c1 == c2 and n1 == n2 and k1 in ('high', 'medium') and k2 in ('high', 'medium')
                  and re.fullmatch(r'[A-Z][A-Za-z0-9]{2,40}', c1) and re.fullmatch(r'[a-z][A-Za-z0-9]{2,40}', n1)
                  and n1.lower() not in GENERIC and (receiver, str(slot)) not in known)
            if not ok: rejected += 1; continue
            out.write(f'{receiver}\t{slot}\t{c1}\t{n1}\n'); known.add((receiver, str(slot))); accepted += 1
    print(f'{accepted} call kinds named in symbols/tu75_slot_sites.tsv, {rejected} answers not used')


# ---- the same fields as a multiple-choice question: pick the Java field this is, from the names the class's methods mention ----
CHOICE_README = """# Naming fields (multiple choice)

Each field below has no name yet. The Java version of its class (and its base classes) mentions the fields listed as
Candidates. In almost every case the field is ONE of the candidates. Read how the code uses the field (its type, what it
is compared with, what it is set to) and pick the single best candidate.

Write answers to `answers_NNN.tsv`, one line per field, tab separated:

    Class<TAB>0xOFFSET<TAB>candidateName<TAB>confidence

- The name MUST be copied exactly from that field's Candidates list. Write the line only if one candidate clearly fits;
  otherwise write nothing for that field.
- confidence is high, medium or low; only high and medium are used.
- Two fields of one class are never the same candidate.
"""
CHOICE_INDEX = os.path.join(WORK, 'naming_choice_index.json')


def make_choice(size, variant='A'):
    bases = hierarchy()
    names = tidy_fields.load_names()
    out_dir = os.path.join(WORK, 'naming_c' if variant == 'A' else 'naming_cb')
    items = collect()
    os.makedirs(out_dir, exist_ok=True)
    open(os.path.join(out_dir, 'README.md'), 'w').write(CHOICE_README)
    ordered = sorted(items, key=lambda k: -len(items[k]))
    candidates = {}
    for cls, offset in ordered:
        used = {nm for c in chain_of(cls, bases) for (cc, o), nm in names.items() if cc == c and o != offset}
        candidates[(cls, offset)] = [w for w in java_vocabulary(cls, bases) if w not in used][:40]
    ordered = [k for k in ordered if len(candidates[k]) >= 1]
    batches = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    for n, batch in enumerate(batches, 1):
        if variant != 'A': batch = batch[::-1]
        text = [f'# Batch {n}: {len(batch)} fields. Answer in answers_{n:03d}.tsv (see README.md).\n']
        for cls, offset in batch:
            options = candidates[(cls, offset)] if variant == 'A' else candidates[(cls, offset)][::-1]
            text.append(f'\n## {cls} 0x{offset:X}  ({len(items[(cls, offset)])} uses)\nCandidates: {", ".join(options)}\n')
            seen, shown = set(), 0
            for relative, i, lines in items[(cls, offset)]:
                if lines[i].strip() in seen: continue
                seen.add(lines[i].strip())
                text.append(f'```\n// {relative}\n' + '\n'.join(l[:170] for l in lines[max(0, i - 2):i + 3]) + '\n```\n')
                shown += 1
                if shown >= 5: break
        open(os.path.join(out_dir, f'batch_{n:03d}.md'), 'w').write(''.join(text))
    json.dump({f'{c}\t{o}': v for (c, o), v in candidates.items()}, open(CHOICE_INDEX, 'w'))
    print(f'{len(ordered)} fields with candidates in {len(batches)} batches -> {out_dir}')


def apply_choice():
    overrides = os.path.join(ROOT, 'symbols', 'tu75_field_overrides.tsv')
    options = json.load(open(CHOICE_INDEX))
    bases = hierarchy()
    taken = collections.defaultdict(dict)
    existing = set()
    for line in open(overrides):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and not line.startswith('#'): existing.add((p[0], int(p[1], 0)))
    for (c, o), nm in tidy_fields.load_names().items(): taken[c][nm] = o
    first, second = read_answers(os.path.join(WORK, 'naming_c')), read_answers(os.path.join(WORK, 'naming_cb'))
    accepted = rejected = 0
    with open(overrides, 'a') as out:
        for key in sorted(set(first) & set(second)):
            cls, offset = key
            if key in existing: continue
            (name, conf), (name_b, conf_b) = first[key], second[key]
            related = chain_of(cls, bases) + [c for c in taken if cls in chain_of(c, bases)]
            clash = any(taken[c].get(name, offset) != offset for c in related)
            ok = (name == name_b and conf in ('high', 'medium') and conf_b in ('high', 'medium')
                  and name in options.get(f'{cls}\t{offset}', []) and not clash)
            if not ok: rejected += 1; continue
            out.write(f'{cls}\t0x{offset:X}\t{name}\n'); existing.add(key); taken[cls][name] = offset; accepted += 1
    print(f'{accepted} names added to symbols/tu75_field_overrides.tsv, {rejected} answers not used')


def promote():
    """A field that two or more subclasses name the same at the same offset, below the end of the base class's own fields, is the
    base class's field: record it for the base (Entity ends near 0x2C0, LivingEntity near 0x5F8)."""
    overrides = os.path.join(ROOT, 'symbols', 'tu75_field_overrides.tsv')
    bases = hierarchy()
    names = tidy_fields.load_names()
    votes = collections.defaultdict(set)
    for (cls, offset), name in names.items(): votes[(offset, name)].add(cls)
    added = 0
    with open(overrides, 'a') as out:
        for (offset, name), classes in sorted(votes.items()):
            if len(classes) < 2: continue
            for base, limit in (('Entity', 0x2C0), ('LivingEntity', 0x5F8)):
                family = [c for c in classes if base in chain_of(c, bases) and c != base]
                if len(family) < 2 or offset >= limit or (base == 'LivingEntity' and offset < 0x2C0): continue
                if (base, offset) in names: continue
                related = chain_of(base, bases)
                if any(names.get((c, o)) == name and o != offset for c in related for o in range(0, 0x1000, 1) if (c, o) in names): continue
                out.write(f'{base}\t0x{offset:X}\t{name}\n'); names[(base, offset)] = name; added += 1
                break
    print(f'{added} names promoted to their base class')


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[:1] == ['promote']:
        promote()
    elif args[:1] == ['make-choice']:
        make_choice(int(args[args.index('--size') + 1]) if '--size' in args else 8, (args[args.index('--variant') + 1] if '--variant' in args else 'A'))
    elif args[:1] == ['apply-choice']:
        apply_choice()
    elif args[:1] == ['make-slots']:
        make_slots(int(args[args.index('--size') + 1]) if '--size' in args else 8, (args[args.index('--variant') + 1] if '--variant' in args else 'A'))
    elif args[:1] == ['apply-slots']:
        apply_slots()
    elif args[:1] == ['make-data']:
        make_data(int(args[args.index('--size') + 1]) if '--size' in args else 8, (args[args.index('--variant') + 1] if '--variant' in args else 'A'))
    elif args[:1] == ['apply-data']:
        apply_data()
    elif args[:1] == ['make']:
        make(int(args[args.index('--size') + 1]) if '--size' in args else 10, (args[args.index('--variant') + 1] if '--variant' in args else 'A'))
    elif args[:1] == ['apply']:
        apply()
    else:
        print(__doc__)
