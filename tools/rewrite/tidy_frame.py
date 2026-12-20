#!/usr/bin/env python3
"""Step 5 of the cleanup: no bare numbers for the places in a function's stack frame.

    tidy_frame.py [--dry]

A rewritten function that has to look like the game's own (same temporaries, in the same places) reserves a stack frame
(`mcx::StackSpace`) and refers to the places in it as `F(88)` or `sp + 24`. Here each place gets a name for what it holds,
declared at the top of the function, and the number is gone:

    constexpr uint32_t text1 = 16, shared1 = 24, shared1Count = 28;
    ...
    stringFrom(sp + text1, ...);    lockInto(mcx::fromAddress<SharedPtr>(sp + shared1), ...);

What a place holds is read from how the code uses it: a string (passed to the string functions; its length and capacity
words follow it), a shared pointer (`lockInto`, `copyShared`; its count word follows), a list, the result of a call that
returns through a pointer, or a plain word. The names are `text1`, `shared2`, ... in the order of the places, so they say
what kind of thing it is, not what it means; the meaning is for whoever reads the function."""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from tidy_addresses import sources, GAME

SP_DECL = re.compile(r'^(\s*)uint32_t sp = mcx::toAddress\(space\.get\(\)\);\s*$')
PLACE = re.compile(r'\bF\((\d+)\)|\bsp \+ (\d+)\b')
FUNCTION_START = re.compile(r'^[A-Za-z_][^\n]*\)\s*(?:const\s*)?\{\s*$')
ROLE_BY_CALLEE = [
    ('text', re.compile(r'(?i)string|wide|text|tidy|assign|key|name')),
    ('shared', re.compile(r'(?i)lockinto|copyshared|sharedptr|makeshared|pin|lock|dropcount')),
    ('list', re.compile(r'(?i)vector|list|push|entries|collect')),
    ('random', re.compile(r'(?i)random')),
    ('result', re.compile(r'(?i)resultfirst|construct|make|create|from|out')),
]
MEMBERS = {'text': {16: 'Length', 20: 'Capacity'}, 'shared': {4: 'Count'}, 'list': {4: 'End', 8: 'CapacityEnd'}}
EXTENT = {'text': 32, 'shared': 8, 'list': 16}


def callee_of(line, index):
    """the name of the innermost call whose parentheses contain position `index`"""
    depth = 0
    for i in range(index - 1, -1, -1):
        c = line[i]
        if c == ')': depth += 1
        elif c == '(':
            if depth == 0:
                m = re.search(r'([\w:<>]+)$', line[:i])
                return m.group(1) if m else ''
            depth -= 1
    return ''


def role_of(callee):
    for role, pattern in ROLE_BY_CALLEE:
        if pattern.search(callee): return role
    return None


def functions(lines):
    """(first line, last line) of each function body at the left margin"""
    i = 0
    while i < len(lines):
        if FUNCTION_START.match(lines[i]):
            j = i + 1
            while j < len(lines) and lines[j] != '}': j += 1
            yield i, j
            i = j
        i += 1


def process(lines, first, last):
    body = lines[first:last + 1]
    decl = next((k for k, l in enumerate(body) if SP_DECL.match(l)), None)
    if decl is None: return None
    places = {}                                     # offset from sp -> {role: votes}
    for k, line in enumerate(body):
        for m in PLACE.finditer(line):
            offset = int(m.group(1)) - 80 if m.group(1) else int(m.group(2))
            votes = places.setdefault(offset, {})
            role = role_of(callee_of(line, m.start()))
            if role: votes[role] = votes.get(role, 0) + 1
    if not places: return None
    # the base of each object: a place with a text/shared/list role; the following words are its members
    chosen = {}
    for offset in sorted(places):
        votes = places[offset]
        role = max(votes, key=votes.get) if votes else None
        chosen[offset] = role
    names, count = {}, {}
    for offset in sorted(chosen):
        role = chosen[offset]
        owner = None
        for base, base_role in ((b, r) for b, r in names.items() if isinstance(r, tuple)):
            pass
        base = max((b for b in names if isinstance(names[b], tuple) and b < offset), default=None)
        if base is not None:
            kind, label = names[base]
            member = MEMBERS.get(kind, {}).get(offset - base)
            if member and offset - base < EXTENT[kind]:
                names[offset] = f'{label}{member}'; continue
        kind = role if role in ('text', 'shared', 'list', 'random', 'result') else 'scratch'
        count[kind] = count.get(kind, 0) + 1
        label = f'{kind}{count[kind]}'
        names[offset] = (kind, label) if kind in EXTENT else label
    flat = {o: (n[1] if isinstance(n, tuple) else n) for o, n in names.items()}
    text = '\n'.join(body)
    for name in set(flat.values()):                     # keep clear of the function's own names
        if re.search(r'\b%s\b' % re.escape(name), text): return None
    def replace(m):
        offset = int(m.group(1)) - 80 if m.group(1) else int(m.group(2))
        return f'sp + {flat[offset]}'
    out = []
    for k, line in enumerate(body):
        out.append(PLACE.sub(replace, line))
        if k == decl:
            indent = SP_DECL.match(line).group(1)
            declared = ', '.join(f'{flat[o]} = {o}' for o in sorted(flat))
            out.append(f'{indent}constexpr uint32_t {declared};')
    return out, len(flat)


def main(dry=False):
    total = changed = skipped = 0
    for path in sources():
        if not path.endswith('.cpp'): continue
        lines = open(path, errors='replace').read().split('\n')
        out, cursor, touched = [], 0, False
        for first, last in functions(lines):
            result = process(lines, first, last)
            if result is None:
                if any(PLACE.search(l) for l in lines[first:last + 1]) and any(SP_DECL.match(l) for l in lines[first:last + 1]): skipped += 1
                continue
            new, n = result
            out.extend(lines[cursor:first]); out.extend(new); cursor = last + 1; touched = True; total += n
        if touched:
            out.extend(lines[cursor:]); changed += 1
            if not dry: open(path, 'w').write('\n'.join(out))
    print(f'{total} stack places named in {changed} files; {skipped} functions left alone (a clash of names)')


if __name__ == '__main__':
    main('--dry' in sys.argv)
