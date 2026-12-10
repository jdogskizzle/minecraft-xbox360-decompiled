#!/usr/bin/env python3
"""Add a __thiscall prototype to a Ghidra compiler spec (.cspec).

Xbox 360 MSVC passes `this` in r3 like any first argument, so the convention is identical to
the default __stdcall; Ghidra only gives class methods a typed `this` parameter when their
calling convention is named __thiscall, so the default prototype is copied under that name.
Idempotent.

    add_thiscall.py path/to/ppc_64_32.cspec
"""
import re
import sys

path = sys.argv[1]
s = open(path).read()
if 'name="__thiscall"' in s:
    sys.exit(0)
m = re.search(r'<default_proto>\s*(<prototype name="__stdcall".*?</prototype>)\s*</default_proto>', s, re.S)
if not m:
    sys.exit(f"{path}: default __stdcall prototype not found")
proto = m.group(1).replace('name="__stdcall"', 'name="__thiscall"', 1)
s = s[:m.end()] + "\n  " + proto + s[m.end():]
open(path, "w").write(s)
print(f"added __thiscall to {path}")
