#!/usr/bin/env python3
"""Removes the later copies of the helper preamble (the `namespace { object, word, ... dropCount ... }` block every
spec repeats) from a source, keeping the first. usage: dedupe_blocks.py <cpp>"""
import re, sys
path = sys.argv[1]
text = open(path).read()
pattern = re.compile(r'namespace \{\nvoid\* object\(uint32_t address\)[\s\S]*?void dropCount\(uint32_t count\) \{\n    if \(count\) mcx::fromAddress<RefCount>\(count\)->release\(\);\n\}\n(?:constexpr[^\n]*\n)*\}\n')
matches = list(pattern.finditer(text))
for m in reversed(matches[1:]):
    text = text[:m.start()] + text[m.end():]
open(path, 'w').write(text)
