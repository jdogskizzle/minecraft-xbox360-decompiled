"""Read Java Edition class and method names from a client jar plus Mojang's official mappings:
per class, its superclass and its methods in declaration (class-file) order, with official
names. Only names and order are read; no code is decompiled."""
import re, struct, zipfile

PRIM = {'byte': 'B', 'char': 'C', 'double': 'D', 'float': 'F', 'int': 'I', 'long': 'J', 'short': 'S', 'boolean': 'Z', 'void': 'V'}

def load_mappings(path):
    """-> (obf class -> named class, {(obf class, obf method, obf arg descriptor): named method})"""
    classes, raw = {}, []
    cur = None
    for line in open(path, encoding='utf-8'):
        if line.startswith('#') or not line.strip(): continue
        if not line.startswith(' '):
            named, obf = line.rstrip(':\n').split(' -> ')
            classes[obf] = named; cur = obf
        else:
            m = re.match(r'\s+(?:\d+:\d+:)?(\S+) ([\w$<>]+)\((.*)\) -> (\S+)', line)
            if m: raw.append((cur, m.group(2), m.group(3), m.group(4)))
    rev = {v: k for k, v in classes.items()}
    def desc(t):
        dims = t.count('[]'); t = t.replace('[]', '')
        d = PRIM.get(t) or 'L' + rev.get(t, t).replace('.', '/') + ';'
        return '[' * dims + d
    methods = {}
    for cls, named, args, obf in raw:
        ad = ''.join(desc(a) for a in args.split(',') if a)
        methods[(cls, obf, ad)] = named
    return classes, methods

def read_class(data):
    """-> (this name, super name, [(access, name, descriptor)]) in class-file order"""
    off = 10; n = struct.unpack_from('>H', data, 8)[0]; pool = [None] * n; i = 1
    while i < n:
        tag = data[off]
        if tag == 1:
            ln = struct.unpack_from('>H', data, off + 1)[0]
            pool[i] = data[off + 3:off + 3 + ln].decode('utf-8', 'replace'); off += 3 + ln
        elif tag in (3, 4): off += 5
        elif tag in (5, 6): off += 9; i += 1
        elif tag in (7, 8, 16, 19, 20): pool[i] = ('ref', struct.unpack_from('>H', data, off + 1)[0]); off += 3
        elif tag in (9, 10, 11, 12, 17, 18): off += 5
        elif tag == 15: off += 4
        else: raise ValueError(tag)
        i += 1
    def cname(idx): return pool[pool[idx][1]] if idx else None
    access, this, sup = struct.unpack_from('>HHH', data, off); off += 6
    ni = struct.unpack_from('>H', data, off)[0]; off += 2 + 2 * ni
    def skip_members(off):
        cnt = struct.unpack_from('>H', data, off)[0]; off += 2; out = []
        for _ in range(cnt):
            acc, nm, ds, ac = struct.unpack_from('>HHHH', data, off); off += 8
            for _ in range(ac):
                ln = struct.unpack_from('>I', data, off + 2)[0]; off += 6 + ln
            out.append((acc, pool[nm], pool[ds]))
        return off, out
    off, _fields = skip_members(off)
    off, methods = skip_members(off)
    return cname(this), cname(sup), methods

def load_classes(jar, mapping_path):
    """-> {simple named class: {'full', 'super' (simple named), 'methods': [(access, name, args)]}}"""
    classes, mnames = load_mappings(mapping_path)
    out = {}
    with zipfile.ZipFile(jar) as z:
        for entry in z.namelist():
            if not entry.endswith('.class') or '/' in entry.split('net/minecraft/')[-1] and entry.startswith('com/'): continue
            obf = entry[:-6].replace('/', '.')
            if obf not in classes: continue
            this, sup, methods = read_class(z.read(entry))
            named = classes[obf]
            ms = []
            for acc, nm, ds in methods:
                args = ds[1:ds.index(')')]
                ms.append((acc, mnames.get((obf, nm, args), nm), args))
            supn = classes.get((sup or '').replace('/', '.'), (sup or '').replace('/', '.'))
            out.setdefault(named.split('.')[-1].split('$')[-1], {'full': named, 'super': supn.split('.')[-1].split('$')[-1], 'methods': ms})
    return out

STATIC, PRIVATE, SYNTH, BRIDGE = 0x8, 0x2, 0x1000, 0x40

def new_virtuals(classes, name):
    """Virtual methods a class declares that its superclasses do not, in declaration order."""
    seen = set(); s = classes.get(name, {}).get('super')
    while s in classes:
        for acc, nm, args in classes[s]['methods']: seen.add((nm, args))
        s = classes[s]['super'] if classes[s]['super'] != s else None
    return [nm for acc, nm, args in classes.get(name, {}).get('methods', [])
            if not acc & (STATIC | PRIVATE | SYNTH | BRIDGE) and not nm.startswith('<') and (nm, args) not in seen]
