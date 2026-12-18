#!/usr/bin/env python3
"""Removes repeated `constexpr mcx::Function<...> name{};` lines (same name) from a rewritten source, keeping the first."""
import re, sys
for p in sys.argv[1:]:
    seen, out = set(), []
    for line in open(p).read().split('\n'):
        m = re.match(r'constexpr mcx::Function<0x[0-9A-Fa-f]+, .*> (\w+)\{\};$', line)
        if m:
            if m.group(1) in seen: continue
            seen.add(m.group(1))
        out.append(line)
    open(p, 'w').write('\n'.join(out))
