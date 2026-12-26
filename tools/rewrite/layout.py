#!/usr/bin/env python3
"""Where the rewritten game source lives, and the tool that keeps it tidy.

work/game has two trees with the same folders:  headers/ (the .h files, and what #include names are relative to)
and src/ (the .cpp files). Under entity/, a class that has subclasses gets a folder named after it, holding its own
files and those of its subclasses; so every Zombie variant sits in zombie/, which sits in monster/, and so on along
the inheritance chain; block/ does the same for the blocks, and the other systems (SYSTEMS) for theirs. Everything else
(shared types and helpers) is in common/.

    python3 tools/rewrite/layout.py        moves every file to where the rule puts it and fixes the includes

New classes are created in headers/entity/ and src/entity/ by the generators, which then run this."""
import glob, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
from decomp import WORK

GAME = os.path.join(WORK, 'game')
HEADERS, SRC = os.path.join(GAME, 'headers'), os.path.join(GAME, 'src')
# classes the shared game.h declares: their .cpp files are placed by the same rule
BUILT_IN_BASE = {'LivingEntity': 'Entity', 'Mob': 'LivingEntity'}
ROOTS = {'Entity', 'Block'}       # the classes at the top of a tree of folders
# the game's other systems: a class stays in its system's folder, with its subclasses in a folder of its name there
SYSTEMS = {'blockentity', 'item', 'worldgen', 'world', 'storage', 'network', 'menu', 'rendering', 'rules',
           'stats', 'audio', 'command', 'platform', 'util'}
SHARED_SOURCES = {'Level', 'SynchedEntityData'}       # sources of classes in game.h that are not entities
CLASS = re.compile(r'^class\s+(\w+)\s*(?::\s*public\s+(\w+))?\s*\{', re.M)


def _files(root, ext):
    return sorted(glob.glob(os.path.join(root, '**', '*' + ext), recursive=True))


def header_index():
    """class name -> header path, for every header in the tree"""
    return {os.path.basename(p)[:-2]: p for p in _files(HEADERS, '.h')}


def plan():
    """{name: relative folder} for every header/source base name, by the inheritance rule"""
    base = dict(BUILT_IN_BASE)
    names = set()
    for path in _files(HEADERS, '.h') + _files(SRC, '.cpp'):
        names.add(os.path.splitext(os.path.basename(path))[0])
    for path in _files(HEADERS, '.h'):
        name = os.path.splitext(os.path.basename(path))[0]
        for m in CLASS.finditer(open(path).read()):
            if m.group(1) == name and m.group(2): base[name] = m.group(2)
    def chain(cls):
        seen = []
        while cls in base and cls not in seen:
            seen.append(cls)
            cls = base[cls]
        return seen + [cls]
    kids = {}
    for c, b in base.items(): kids.setdefault(b, []).append(c)
    def folder_of_family(cls):                  # the folder a class with subclasses owns
        if cls in ROOTS: return cls.lower()
        return folder_of_family(base[cls]) + '/' + cls.lower()
    top = {}
    for tree, ext in ((SRC, '.cpp'), (HEADERS, '.h')):
        for path in _files(tree, ext): top[os.path.splitext(os.path.basename(path))[0]] = os.path.relpath(path, tree).split(os.sep)[0]
    out = {}
    for name in names:
        if top[name] in SYSTEMS:
            line = [c for c in chain(name) if top.get(c) == top[name]]
            parents = [c for c in reversed(line[1:])] + ([name] if any(top.get(k) == top[name] for k in kids.get(name, ())) else [])
            out[name] = '/'.join([top[name]] + [c.lower() for c in parents if c.lower() != top[name]])
            continue
        if name in SHARED_SOURCES or not ROOTS & set(chain(name)):
            out[name] = 'common'
            continue
        if name in base or name in ROOTS:
            out[name] = folder_of_family(name) if name in kids or name in ROOTS else folder_of_family(base[name])
        else:
            out[name] = 'common'
    return out


def locate_header(cls):
    return header_index().get(cls)


def locate_source(cls):
    for p in _files(SRC, '.cpp'):
        if os.path.basename(p) == cls + '.cpp': return p
    return None


def relayout(verbose=True):
    """Moves headers and sources into place (git mv when the tree is a repository), then rewrites the includes."""
    os.makedirs(HEADERS, exist_ok=True)
    os.makedirs(SRC, exist_ok=True)
    legacy = os.path.join(GAME, 'entity')
    git = os.path.isdir(os.path.join(GAME, '.git'))
    def move(src, dst):
        if os.path.abspath(src) == os.path.abspath(dst): return
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        # a file git does not know yet (just written) is moved plainly
        if git and subprocess.run(['git', '-C', GAME, 'mv', os.path.relpath(src, GAME), os.path.relpath(dst, GAME)], capture_output=True).returncode == 0: return
        os.rename(src, dst)
    # the first time: the flat layout (game.h, ai/, entity/) becomes headers/ and src/
    if os.path.isfile(os.path.join(GAME, 'game.h')): move(os.path.join(GAME, 'game.h'), os.path.join(HEADERS, 'game.h'))
    if os.path.isdir(os.path.join(GAME, 'ai')):
        for p in glob.glob(os.path.join(GAME, 'ai', '*')): move(p, os.path.join(HEADERS, 'ai', os.path.basename(p)))
    if os.path.isdir(legacy):
        for p in sorted(glob.glob(os.path.join(legacy, '*'))):
            tree = HEADERS if p.endswith('.h') else SRC
            move(p, os.path.join(tree, 'entity', os.path.basename(p)))
    folders = plan()
    moved = 0
    for tree, ext in ((HEADERS, '.h'), (SRC, '.cpp')):
        for path in _files(tree, ext):
            name = os.path.splitext(os.path.basename(path))[0]
            if name == 'game' or os.path.relpath(path, tree).startswith('ai' + os.sep): continue
            want = os.path.join(tree, folders[name], os.path.basename(path))
            if os.path.abspath(path) != os.path.abspath(want):
                move(path, want)
                moved += 1
    # includes name headers relative to headers/
    index = header_index()
    rel = {n: os.path.relpath(p, HEADERS).replace(os.sep, '/') for n, p in index.items()}
    fixed = 0
    for path in _files(HEADERS, '.h') + _files(SRC, '.cpp'):
        text = open(path).read()
        def fix(m):
            name = os.path.splitext(os.path.basename(m.group(1)))[0]
            return f'#include "{rel[name]}"' if name in rel else m.group(0)
        new = re.sub(r'#include "((?:[\w]+/)*[\w]+\.h)"', fix, text)
        if new != text:
            open(path, 'w').write(new)
            fixed += 1
    for d in sorted((p for p in glob.glob(os.path.join(GAME, '**'), recursive=True) if os.path.isdir(p)), key=len, reverse=True):
        if not os.listdir(d): os.rmdir(d)
    if verbose: print(f'{moved} files moved, {fixed} files had their includes rewritten')
    return rel


if __name__ == '__main__':
    relayout()
