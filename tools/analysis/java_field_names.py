#!/usr/bin/env python3
"""Name fields from the Java version: a method that has a Java counterpart (same class and method name in
work/java_facts_*.json) and touches exactly one field of its own (or inherited) class in Java, while the game's
code reads or writes exactly one member of `this`, is evidence that the member is that field. Several agreeing
methods make it a name. Writes symbols/tu75_fields_java.tsv (class, offset, name, votes): names only.

    java_field_names.py [output.tsv]"""
import collections, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from decomp import ROOT, WORK, functions

OFFSET = re.compile(r'this->field_0x([0-9a-f]+)')
MIN_VOTES = 4


def main(out_path=None):
    facts = json.load(open(os.path.join(WORK, 'java_facts_1.14.4.json')))
    def chain(cls):
        out = []
        while cls in facts and cls not in out:
            out.append(cls); cls = facts[cls].get('super')
        return out
    votes = collections.defaultdict(collections.Counter)
    methods_seen = collections.defaultdict(lambda: collections.defaultdict(set))
    for name, address, text in functions():
        if '::' not in name: continue
        cls, method = name.rsplit('::', 1)
        if cls not in facts: continue
        java = [m for m in facts[cls]['methods'] if m['name'] == method]
        if len(java) != 1: continue
        own = []
        for ref in java[0]['refs']:
            if '.' not in ref: continue
            owner, field = ref.split('.', 1)
            if owner in chain(cls) and field.isalpha() and len(field) > 2 and not field.isupper() and field not in own: own.append(field)
        offsets = []
        for m in OFFSET.finditer(text):
            o = int(m.group(1), 16)
            if o not in offsets: offsets.append(o)
        if len(own) == 1 and len(offsets) == 1:
            votes[(cls, offsets[0])][own[0]] += 3; methods_seen[(cls, offsets[0])][own[0]].add(method)
        elif own and len(own) == len(offsets) and len(own) <= 4:
            for o, f in zip(offsets, own): votes[(cls, o)][f] += 1; methods_seen[(cls, o)][f].add(method)
    out_path = out_path or os.path.join(ROOT, 'symbols', 'tu75_fields_java.tsv')
    rows = []
    for (cls, offset), counter in sorted(votes.items()):
        name, n = counter.most_common(1)[0]
        others = sum(counter.values()) - n
        # a name needs two different methods to agree, and a member of the very start of an object is the object's own header
        if n >= MIN_VOTES and n > 2 * others and len(methods_seen[(cls, offset)][name]) >= 2 and offset >= 0x20:
            rows.append((cls, offset, name, n))
    with open(out_path, 'w') as f:
        f.write('# Field names from Java method references (tools/analysis/java_field_names.py): class, offset, name, votes.\n')
        for cls, offset, name, n in rows: f.write(f'{cls}\t0x{offset:X}\t{name}\t{n}\n')
    print(f'{len(rows)} field names from {len(votes)} candidates -> {out_path}')


if __name__ == '__main__':
    main(*sys.argv[1:2])
