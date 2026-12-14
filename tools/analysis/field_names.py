#!/usr/bin/env python3
"""Name fields from the save and load routines: where a member of `this` is written under a key,
or read from a key and stored in a member, the key names the field. Writes
symbols/tu75_fields.tsv (class, offset, name: names only). Offsets that get two different
names, and names that get two offsets, are left out.

    field_names.py [output.tsv]"""
import collections, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decomp import ROOT, functions, string_at

ROUTINE = re.compile(r'(.+)::(addAdditionalSaveData|readAdditionalSaveData|addSaveData|loadSaveData|load|save)$')
# key strings become locals: std::wstring::wstring(local, 0x82...) or ::assign(local, 0x82..., len)
STRING = re.compile(r'std::wstring::(?:wstring|assign)\(\(?(\w+)\)?,0xffffffff(82[0-9a-f]{6})')
# a plain member of this: *(type *)(base + 0xOFF) or base->field_0xOFF
MEMBER = r'(?:\*\((\w+) \*\)\((?:\(int\))?(\w+) \+ (0x[0-9a-f]+|\d+)\)|(\w+)->field_0x([0-9a-f]+))'
CAST = r'(?:\([\w ]+\*?\))*'
PUT = re.compile(r'(?:CompoundTag::put\w+|Function_[0-9A-F]+)\([^;]*?,(\w+),' + CAST + MEMBER + r'(?: & 0x[0-9a-f]+)?\);', re.S)
GET = re.compile(r'(\w+) = ' + CAST + r'CompoundTag::get\w+\([^;]*?,(\w+)\);')
STORE = re.compile(r'^\s*' + MEMBER + r' = ' + CAST + r"(\w+)(?: != '\\0')?;")


def camel(key):
    words = [w for w in re.split(r'[^A-Za-z0-9]+', key) if w]
    if not words or not words[0][0].isalpha():
        return None
    first = words[0]
    first = first.lower() if first.isupper() else first[0].lower() + first[1:]
    return first + ''.join(w[0].upper() + w[1:] for w in words[1:])


def member(groups, this):
    """The offset if the five MEMBER groups are a member of `this`."""
    _, base, offset, base2, offset2 = groups
    if base and base in this:
        return int(offset, 0)
    if base2 and base2 in this:
        return int(offset2, 16)
    return None


def main():
    found = collections.defaultdict(collections.Counter)      # (class, offset) -> names
    for name, _, text in functions():
        m = ROUTINE.match(name)
        if not m or m.group(1) == 'CompoundTag':
            continue
        owner = m.group(1)
        # `this` as the decompiler shows it: the parameter, or what the register-save helper returns
        this = {'this'} | set(re.findall(r'(\w+) = (?:\([\w ]+\*?\))?__savegprlr_\d+\(\);', text))
        keys, values = {}, {}
        for statement in re.split(r'(?<=[;{}])\n', text):
            line = ' '.join(statement.split())
            s = STRING.search(line)
            if s:
                key = string_at(int(s.group(2), 16))
                keys[s.group(1)] = key and camel(key)
            p = PUT.search(line)
            if p and keys.get(p.group(1)):
                off = member(p.groups()[1:6], this)
                if off:
                    found[owner, off][keys[p.group(1)]] += 1
            g = GET.search(line)
            if g:
                values[g.group(1)] = keys.get(g.group(2))
            st = STORE.match(line)
            if st and values.get(st.group(6)):
                off = member(st.groups()[0:5], this)
                if off:
                    found[owner, off][values.pop(st.group(6))] += 1

    offsets = collections.Counter((owner, n) for (owner, _), names in found.items() for n in names)
    rows = [(owner, off, next(iter(names))) for (owner, off), names in found.items()
            if len(names) == 1 and offsets[owner, next(iter(names))] == 1]
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'symbols', 'tu75_fields.tsv')
    with open(out, 'w') as f:
        f.write('# Field names from the save/load keys (tools/analysis/field_names.py): class, offset, name.\n')
        f.writelines(f'{owner}\t0x{off:x}\t{n}\n' for owner, off, n in sorted(rows))
    print(f'{len(rows)} fields in {len({r[0] for r in rows})} classes; '
          f'{len(found) - len(rows)} ambiguous offsets left out')


if __name__ == '__main__':
    main()
