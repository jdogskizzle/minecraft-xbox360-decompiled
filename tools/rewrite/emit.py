"""Shared by the generators that write into work/game: add a method to a class's header and source.

    add_method(cls, declaration, definition)   declaration like 'void registerAttributes();'
"""
import atexit, glob, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import WORK
from match import Hierarchy
sys.path.insert(0, HERE)
import layout

GAME = os.path.join(WORK, 'game')
HEADERS, SRC = layout.HEADERS, layout.SRC
NOTE = '// Generated from the game\'s code by tools/rewrite; edit freely, it is not regenerated.\n'
_h = None


def hierarchy():
    global _h
    if _h is None: _h = Hierarchy()
    return _h


def known_elsewhere(cls):
    """true when the shared game headers (game.h, the generated registries) already name class cls"""
    for path in [os.path.join(HEADERS, 'game.h')] + glob.glob(os.path.join(WORK, 'recomp', 'gen', 'mcx', 'gen', '*.h')):
        if os.path.exists(path) and re.search(rf'\b(class|struct)\s+{cls}\b|using\s+mcx::game::{cls}\b', open(path).read()): return True
    return False


def header_of(cls):
    """the header declaring class cls (creating it, and its bases', when missing)"""
    for path in glob.glob(os.path.join(GAME, '**', '*.h'), recursive=True):
        if re.search(rf'^class\s+{cls}\b[^;{{]*\{{', open(path).read(), re.M): return path
    base = hierarchy().base.get(cls)
    if base and re.fullmatch(r'\w+', base) and known_elsewhere(base):
        base, include = None, '#include "game.h"'      # a game class the shared headers only forward-declare: no base
    elif base and re.fullmatch(r'\w+', base):
        include = f'#include "{os.path.relpath(header_of(base), HEADERS)}"'
    else:
        base, include = None, '#include "game.h"'
    path = os.path.join(HEADERS, 'entity', f'{cls}.h')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atexit.register(layout.relayout, False)         # the class moves into its family's folder when the tool is done
    open(path, 'w').write(f'{NOTE}#pragma once\n{include}\n\nclass {cls}{" : public " + base if base else ""} {{\npublic:\n}};\n')
    return path


def source_of(cls, header):
    for cand in glob.glob(os.path.join(GAME, '**', '*.cpp'), recursive=True):
        if re.search(rf'^[\w*:<> ]+\s{cls}::', open(cand).read(), re.M): return cand
    return os.path.join(SRC, 'entity', f'{cls}.cpp')


def declared(cls, method):
    header = header_of(cls)
    text = open(header).read()
    m = re.search(rf'^class\s+{cls}\b[^{{]*\{{', text, re.M)
    end = text.index('\n};', m.end())
    return re.search(rf'\b{method}\(', text[m.end():end]) is not None


def add_method(cls, declaration, definition, include=None):
    header = header_of(cls)
    text = open(header).read()
    m = re.search(rf'^class\s+{cls}\b[^{{]*\{{', text, re.M)
    end = text.index('\n};', m.end())
    text = text[:end] + '\n    ' + declaration + text[end:]
    if include and include not in text:
        text = text.replace('#pragma once\n', f'#pragma once\n{include}\n', 1)
    open(header, 'w').write(text)
    source = source_of(cls, header)
    new = not os.path.exists(source)
    with open(source, 'a') as f:
        if new: f.write(f'{NOTE}#include "{os.path.relpath(header, GAME)}"\n\n')
        f.write('\n' + definition.rstrip('\n') + '\n')
