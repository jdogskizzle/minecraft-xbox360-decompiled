"""What each Java method refers to: strings, numbers, calls and fields, with Mojang's official
names. Read from `javap` listings of the client jar, used only to match names; nothing of it is
kept in the repository (the result is cached in work/java_facts_<version>.json)."""
import json, os, re, subprocess, zipfile

from java_methods import load_mappings, PRIM, STATIC, PRIVATE, SYNTH, BRIDGE

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def simple(name):
    return name.split('.')[-1].split('$')[-1]


def field_mappings(path):
    """{(obf class, obf field): named field}"""
    out, cur = {}, None
    for line in open(path, encoding='utf-8'):
        if line.startswith('#'):
            continue
        if not line.startswith(' '):
            cur = line.rstrip(':\n').split(' -> ')[1]
        else:
            m = re.match(r'\s+(\S+) ([\w$]+) -> (\S+)$', line.rstrip('\n'))
            if m:
                out[cur, m.group(3)] = m.group(2)
    return out


def descriptor_args(desc):
    return re.findall(r'\[*(?:L[^;]+;|[BCDFIJSZ])', desc[1:desc.index(')')])


def build(version):
    jar = f'{ROOT}/third_party/java/{version}/client.jar'
    mapping = f'{ROOT}/third_party/java/{version}/client.txt'
    classes, methods = load_mappings(mapping)
    fields = field_mappings(mapping)
    with zipfile.ZipFile(jar) as z:
        present = {e[:-6].replace('/', '.') for e in z.namelist() if e.endswith('.class')}
    wanted = sorted(o for o, n in classes.items() if n.startswith('net.minecraft.') and o in present)
    listing = []
    for i in range(0, len(wanted), 400):
        listing.append(subprocess.run([f'{ROOT}/third_party/jdk/bin/javap', '-c', '-p', '-s', '-cp', jar] + wanted[i:i + 400],
                                      capture_output=True, text=True, check=True).stdout)
    supers, out = {}, {}

    def method_name(owner, name, desc):
        args = ''.join(descriptor_args(desc))
        c = owner
        for _ in range(12):
            if (c, name, args) in methods:
                return methods[c, name, args]
            c = supers.get(c)
            if not c:
                break
        return name

    blocks = []
    for text in listing:
        for block in re.split(r'^(?=(?:public |final |abstract |static )*(?:class|interface|enum) )', text, flags=re.M):
            head = re.match(r'(?:\w+ )*?(?:class|interface|enum) ([\w.$]+)(?:<.*?>)?(?: extends ([\w.$]+))?', block)
            if head:
                obf = head.group(1)
                supers[obf] = head.group(2) if head.group(2) in classes else None
                blocks.append((obf, block))
    for obf, block in blocks:
        found = []
        for part in re.split(r'\n\n', block):
            d = re.search(r'descriptor: (\([^)]*\)\S+)', part)
            h = re.search(r'^  (\S.*?)\(.*\).*;\n\s+descriptor', part, re.M)
            if not d or not h:
                continue
            words = h.group(1).split()
            raw, desc = words[-1], d.group(1)
            if raw.startswith(obf) or raw == obf:
                name = '<init>'
            else:
                name = method_name(obf, raw, desc)
            record = {'name': name, 'argc': len(descriptor_args(desc)), 'args': descriptor_args(desc),
                      'ret': desc[desc.index(')') + 1:], 'static': 'static' in words,
                      'private': 'private' in words, 'strings': [], 'numbers': [], 'calls': [], 'refs': []}
            for line in part.split('\n'):
                c = re.search(r'// (Method|InterfaceMethod|Field|String|float|double|int|long) (.*)$', line)
                if c:
                    kind, value = c.groups()
                    if kind == 'String':
                        record['strings'].append(value)
                    elif kind in ('float', 'double', 'int', 'long'):
                        record['numbers'].append(float(value.rstrip('fdl')))
                    else:
                        m = re.match(r'(?:"?([\w/$]+)"?\.)?"?([\w$<>]+)"?:(.*)', value)
                        if not m:
                            continue
                        owner = (m.group(1) or obf).replace('/', '.')
                        if kind == 'Field':
                            named = fields.get((owner, m.group(2)), m.group(2))
                            record['refs'].append(f'{simple(classes.get(owner, owner))}.{named}')
                        elif m.group(2) != '<init>':
                            record['calls'].append(method_name(owner, m.group(2), m.group(3)))
                else:
                    c = re.search(r'\b(?:bipush|sipush)\s+(-?\d+)', line)
                    if c:
                        record['numbers'].append(float(c.group(1)))
            found.append(record)
        parent = supers.get(obf)
        out[simple(classes[obf])] = {'super': simple(classes[parent]) if parent else None, 'methods': found}
    return out


def load(version='1.14.4'):
    cache = f'{ROOT}/work/java_facts_{version}.json'
    if not os.path.exists(cache):
        json.dump(build(version), open(cache, 'w'))
    return json.load(open(cache))
