"""Shared helpers for the analysis tools: read the local decompiled output, the RTTI class
hierarchy and strings from the decrypted image. Everything is read from the git-ignored work/
folder; nothing here contains game code."""
import collections, glob, os, re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORK = os.path.join(ROOT, os.environ.get('MCX_WORK_DIR', 'work').lstrip('./') or 'work')
FUNC = re.compile(r'^// (\S+) @ ([0-9a-f]+)\n(.*?)(?=^// \S+ @ [0-9a-f]+$|\Z)', re.S | re.M)

def functions(subdir='decomp', pattern='**/*.c'):
    """Yield (name, address, text) for every decompiled function."""
    for path in glob.glob(os.path.join(WORK, subdir, pattern), recursive=True):
        for m in FUNC.finditer(open(path, errors='replace').read()):
            yield m.group(1), m.group(2), m.group(3)

def hierarchy():
    """class -> set of direct bases, from work/rtti_classes.tsv."""
    direct = collections.defaultdict(set)
    for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
        p = line.rstrip('\n').split('\t')
        if p[0] != 'class':
            direct[p[0]] |= {b.strip() for b in p[1].split(', ') if b.strip()}
    return direct

def family(base, direct=None):
    """base and every class derived from it."""
    direct = direct or hierarchy()
    memo = {}
    def derives(c, depth=0):
        if c in memo: return memo[c]
        r = depth < 40 and any(b == base or derives(b, depth + 1) for b in direct.get(c, ()))
        memo[c] = r
        return r
    return {c for c in direct if derives(c)} | {base}

_IMG = None
def string_at(va):
    """UTF-16BE or ASCII string at a virtual address of the image, or None."""
    global _IMG
    if _IMG is None:
        _IMG = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
    o = va - 0x82000000
    s = []
    while 0 <= o < len(_IMG) - 2 and len(s) < 80:
        c = int.from_bytes(_IMG[o:o + 2], 'big')
        if c == 0 or not 32 <= c < 127: break
        s.append(chr(c)); o += 2
    if len(s) >= 2: return ''.join(s)
    o = va - 0x82000000; a = []
    while 0 <= o < len(_IMG) and 32 <= _IMG[o] < 127 and len(a) < 80:
        a.append(chr(_IMG[o])); o += 1
    return ''.join(a) if len(a) >= 2 and o < len(_IMG) and _IMG[o] == 0 else None

def library(address):
    """True for platform and middleware code (symbols/tu75_regions.tsv)."""
    value = int(address, 16)
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_regions.tsv')):
        if not line.startswith('#'):
            start, end = line.split('\t')[:2]
            if int(start, 16) <= value < int(end, 16):
                return True
    return False

def signature(text):
    """(return type, parameter list without this) parsed from a decompiled function header."""
    head = ' '.join(text.split('{', 1)[0].split())
    m = re.search(r'(\S+)\s+(?:__thiscall\s+)?\S+\((.*)\)\s*$', head)
    if not m: return None, None
    args = [a.strip() for a in m.group(2).split(',') if a.strip() and a.strip() != 'void']
    if args and 'this' in args[0]: args = args[1:]
    return m.group(1), args
