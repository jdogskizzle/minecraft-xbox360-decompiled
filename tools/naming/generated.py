#!/usr/bin/env python3
"""Name compiler-generated startup, shutdown and factory code by exact pattern (no reading):
  globalInitializer_<address>   builds global objects and registers their atexit destructor
  globalDestructor_<address>    the atexit destructor of a global string
  <Class>::create               allocates a Class and returns it in a shared_ptr
These are named so they stop counting as unknown, and kept apart from game logic: the progress
page counts them separately. Appends to symbols/tu75.tsv.

    generated.py"""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import ROOT, functions, library

AUTO = re.compile(r'^(Function_[0-9A-Fa-f]+|FUN_[0-9a-f]+)$')


def main():
    path = os.path.join(ROOT, 'symbols', 'tu75.tsv')
    known = {l.split('\t')[0].lower() for l in open(path) if not l.startswith('#')}
    rows = []
    for name, address, text in functions():
        if not AUTO.match(name) or library(address) or address.lower() in known or len(text) > 1500:
            continue
        body = text.split('{', 1)[-1]
        factory = re.search(r'_Ref_count<(\w+)>', body)
        if re.search(r'(Function_82B90500|FUN_82b90500)\(', body):
            new = f'globalInitializer_{address.upper()}'
        elif re.search(r'operator_delete\(_?DAT_', body) and re.search(r'DAT_\w+ = (0xf|7);', body):
            new = f'globalDestructor_{address.upper()}'
        elif factory and 'operator_new' in body and len(body) < 900:
            new = f'{factory.group(1)}::create'
        else:
            continue
        rows.append(f'{address.upper()}\tfunc\t{new}\t\tcompiler-generated pattern (tools/naming/generated.py)\n')
    with open(path, 'a') as f:
        f.writelines(rows)
    print(f'{len(rows)} generated functions named')


if __name__ == '__main__':
    main()
