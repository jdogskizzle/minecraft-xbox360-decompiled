#!/usr/bin/env python3
"""Keeps the named constants next to the class they belong to.

The cleanup tools (tidy_addresses, tidy_slots, tidy_fields, tidy_numbers) name numbers in the rewritten source. Their
constants are not kept in one long file each: the constants of `LocalPlayer` sit at the end of LocalPlayer.h, between two
marker comments the tools own, as

    // ---- field offsets of LocalPlayer (written by tools/rewrite/tidy_fields.py) ----
    namespace game::field::LocalPlayer { constexpr uint32_t connection = 0x868; }
    // ---- end ----

A name that belongs to no class with a header (a library type, a registry) goes into common/Layouts.h; one of a class that
game.h declares goes at the end of game.h. `gather` reads all of a kind's blocks back as one text, `distribute` writes a text
out again, and the source files get the includes they need."""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis')); sys.path.insert(0, HERE)
from decomp import WORK

GAME = os.path.join(WORK, 'game')
HEADERS = os.path.join(GAME, 'headers')
SRC = os.path.join(GAME, 'src')
SHARED_NAMES = {'field': 'SharedFieldOffsets.h', 'slot': 'SharedSlots.h', 'addr': 'SharedAddresses.h', 'size': 'SharedSizes.h'}


def shared_file(kind):
    return os.path.join(HEADERS, 'common', SHARED_NAMES[kind])


LAYOUTS = shared_file('field')
GAME_H = os.path.join(HEADERS, 'game.h')
PRELUDE = os.path.join(HEADERS, 'common', 'Prelude.h')
KINDS = {
    'field': ('field offsets', 'tidy_fields.py'),
    'slot': ('virtual slots', 'tidy_slots.py'),
    'addr': ('function addresses', 'tidy_addresses.py'),
    'size': ('object sizes', 'tidy_numbers.py'),
}
BLOCK = re.compile(r'// ---- (?P<what>[\w ]+?) of (?P<group>\w+) \(written by tools/rewrite/\w+\.py\) ----\n(?P<body>.*?)// ---- end ----\n', re.S)
GROUP = re.compile(r'namespace (\w+) \{(.*?)\n\}', re.S)


def headers():
    for root, _, files in os.walk(HEADERS):
        for f in files:
            if f.endswith('.h'): yield os.path.join(root, f)


def header_index():
    return {os.path.splitext(os.path.basename(p))[0]: p for p in headers()}


def game_classes():
    return set(re.findall(r'(?m)^class (\w+)\b[^;{]*\{', open(GAME_H).read()))


GENERIC_GROUPS = {'unclassified', 'Vector', 'SharedPtr', 'WString', 'Box', 'runtime', 'inferred', 'unnamed'}
_USERS = {}
_CONSTANT_USERS = {}


def users(kind):
    """group -> {source file's class: uses}: who refers to `kind::Group::` (a constant of a class with no header is kept with its busiest user)"""
    if kind not in _USERS:
        counts = {}
        pattern = re.compile(r'\b%s::(\w+)::' % kind)
        for root, _, files in os.walk(SRC):
            for f in files:
                if not f.endswith('.cpp'): continue
                for group in pattern.findall(open(os.path.join(root, f), errors='replace').read()):
                    counts.setdefault(group, {})
                    counts[group][os.path.splitext(f)[0]] = counts[group].get(os.path.splitext(f)[0], 0) + 1
        _USERS[kind] = counts
    return _USERS[kind]


def constant_users(kind):
    """(group, name) -> {class of the source file: uses}"""
    if kind not in _CONSTANT_USERS:
        counts = {}
        pattern = re.compile(r'\b%s::(\w+)::(\w+)' % kind)
        for root, _, files in os.walk(SRC):
            for f in files:
                if not f.endswith('.cpp'): continue
                user = os.path.splitext(f)[0]
                for key in pattern.findall(open(os.path.join(root, f), errors='replace').read()):
                    counts.setdefault(key, {})
                    counts[key][user] = counts[key].get(user, 0) + 1
        _CONSTANT_USERS[kind] = counts
    return _CONSTANT_USERS[kind]


_HEADER_USERS = {}


def header_users(kind):
    """the groups, and the (group, name) pairs, that the headers' own code refers to: those have to be where every file sees them"""
    if kind not in _HEADER_USERS:
        found = set()
        for path in headers():
            text = BLOCK.sub('', open(path, errors='replace').read())
            for group, name in re.findall(r'\b%s::(\w+)::(\w+)' % kind, text): found |= {group, (group, name)}
        _HEADER_USERS[kind] = found
    return _HEADER_USERS[kind]


def target_of_constant(kind, group, name, index, builtin):
    if (group, name) in header_users(kind): return shared_file(kind)
    counts = constant_users(kind).get((group, name), {})
    if len(counts) >= 2: return shared_file(kind)          # used by several classes: it belongs to none of them
    for user in sorted(counts, key=lambda u: (-counts[u], u)):
        if user in index and user not in ('game', 'Layouts'): return index[user]
    return shared_file(kind)


def target(group, index, builtin, kind=None):
    if group in index and group not in ('game', 'Layouts'): return index[group]
    if kind and group not in GENERIC_GROUPS:
        if group in header_users(kind): return shared_file(kind)
        counts = users(kind).get(group, {})
        for user in sorted(counts, key=lambda u: (-counts[u], u)):
            if user in index: return index[user]
        return shared_file(kind or 'field')


def gather(kind, legacy=None):
    """all blocks of this kind, as one text of `namespace Group { ... }` sections (and the legacy single file, if it still exists)"""
    what, _ = KINDS[kind]
    parts = {}
    for path in headers():
        for m in BLOCK.finditer(open(path, errors='replace').read()):
            if m.group('what') != what: continue
            body = re.search(r'namespace [\w:]+ \{(.*?)\n\}', m.group('body'), re.S)
            parts[m.group('group')] = parts.get(m.group('group'), '') + (body.group(1) if body else '')
    text = ''
    if legacy and os.path.exists(legacy):
        for g, body in GROUP.findall(open(legacy).read().replace('namespace game::%s {' % kind, '')):
            parts.setdefault(g, body)
    for group in sorted(parts): text += f'namespace {group} {{{parts[group]}\n}}\n'
    return text


def distribute(kind, text, legacy=None):
    """write the sections of `text` into the headers of their classes, removing what the tools wrote there before"""
    what, tool = KINDS[kind]
    for path in (shared_file(k) for k in KINDS):
        if not os.path.exists(path):
            open(path, 'w').write('// Constants used by several classes, so kept with none of them.\n#pragma once\n#include <cstdint>\n')
    index, builtin = header_index(), game_classes()
    sections = {}
    for group, body in GROUP.findall(text): sections[group] = body
    by_file = {}
    for group, body in sections.items():
        if group in GENERIC_GROUPS:        # a group of no class: each constant goes with the class that uses it most
            for line in body.split('\n'):
                m = re.match(r'\s*constexpr \w+ (\w+) =', line)
                if m:
                    path = target_of_constant(kind, group, m.group(1), index, builtin)
                    by_file.setdefault(path, {}).setdefault(group, '')
                    by_file[path][group] += '\n' + line
        else:
            by_file.setdefault(target(group, index, builtin, kind), {})[group] = body
    for path in set(headers()) | set(by_file):
        if not os.path.exists(path) and path not in by_file: continue
        old = open(path, errors='replace').read() if os.path.exists(path) else '// Constants that belong to no class with a header of its own.\n#pragma once\n#include <cstdint>\n'
        stripped = BLOCK.sub(lambda m: '' if m.group('what') == what else m.group(0), old).rstrip('\n') + '\n'
        stripped = re.sub(r'\n{3,}', '\n\n', stripped)        # the gap a removed block leaves
        blocks = ''
        for group in sorted(by_file.get(path, {})):
            ns = f'game::{kind}::{group}'
            ctype = 'int' if kind == 'slot' else 'uint32_t'
            blocks += (f'// ---- {what} of {group} (written by tools/rewrite/{tool}) ----\n'
                       f'namespace {ns} {{{by_file[path][group]}\n}}\n// ---- end ----\n')
        new = stripped + ('\n' + blocks if blocks else '')
        if new != old: open(path, 'w').write(new)
    if legacy and os.path.exists(legacy): os.remove(legacy)
    ensure_game_h(kind, legacy)


def ensure_game_h(kind, legacy=None):
    """the prelude every header starts with names the namespaces and brings in the constants shared by several classes"""
    text = open(PRELUDE).read()
    if legacy: text = text.replace('#include "common/%s"\n' % os.path.basename(legacy), '')
    alias = f'namespace game::{kind} {{}}\nnamespace {kind} = game::{kind};\n'
    if alias not in text:
        marker = 'using mcx::game::Attributes;'
        text = text.replace(marker, alias + '\n' + marker, 1) if marker in text else text + alias
    for name in SHARED_NAMES.values():
        include = '#include "common/%s"\n' % name
        if include not in text: text = text.replace('#include <mcx/gen/registries.h>\n', '#include <mcx/gen/registries.h>\n' + include, 1)
    open(PRELUDE, 'w').write(text)


def include_graph():
    graph = {}
    for path in headers():
        graph[path] = [os.path.join(HEADERS, m) for m in re.findall(r'#include "([^"]+)"', open(path, errors='replace').read())]
    return graph


def reach(path, graph, seen=None):
    seen = seen if seen is not None else set()
    for dep in graph.get(path, []):
        if dep not in seen: seen.add(dep); reach(dep, graph, seen)
    return seen


def add_includes():
    """every source file includes the header of each class whose constants it uses (unless a header it already includes does)"""
    index, builtin = header_index(), game_classes()
    graph = include_graph()
    added = 0
    uses = re.compile(r'\b(field|slot|addr|size)::(\w+)::(\w+)')
    for root, _, files in os.walk(SRC):
        for f in files:
            if not f.endswith('.cpp'): continue
            path = os.path.join(root, f)
            text = open(path, errors='replace').read()
            # an include of a constants header that does not exist (an earlier run wrote it before the file was placed) goes
            text = '\n'.join(l for l in text.split('\n') if not (l.startswith('#include "common/') and re.search(r'(Constants|Shared\w*)\.h"', l)
                                                                  and not os.path.exists(os.path.join(HEADERS, l.split('"')[1]))))
            direct = [os.path.join(HEADERS, m) for m in re.findall(r'#include "([^"]+)"', text)]
            reachable = set(direct)
            for d in direct: reachable |= reach(d, graph)
            reachable.add(PRELUDE)
            for d in list(reachable): reachable |= reach(d, graph) if d in graph else set()
            needed = set()
            for kind, group, name in uses.findall(text):
                t = target_of_constant(kind, group, name, index, builtin) if group in GENERIC_GROUPS else target(group, index, builtin, kind)
                if t not in reachable: needed.add(t)
            if text != open(path, errors='replace').read(): open(path, 'w').write(text)
            if needed:
                lines = text.split('\n')
                at = next((k for k, l in enumerate(lines) if l.startswith('#include "')), 0)
                for t in sorted(needed):
                    lines.insert(at + 1, '#include "%s"' % os.path.relpath(t, HEADERS).replace(os.sep, '/'))
                    added += 1
                open(path, 'w').write('\n'.join(lines))
    return added
