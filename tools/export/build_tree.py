#!/usr/bin/env python3
"""Reorganise the decompiled output into a readable source tree: work/src/.

  <system>/<Class>.c     one file per class: base classes, fields and virtual methods first, then
                         the methods (constructors, virtual in slot order, others), then helper
                         functions that only that class's code calls
  library/               platform and middleware code, by library
  README.md, <system>/INDEX.md   what is where

Everything is derived from work/decomp, the symbol files and the call graph; nothing here is
new analysis. Decompiler noise (register save/restore helpers, warning comments) is removed.

    build_tree.py"""
import collections, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import ROOT, WORK, functions, library, string_at
from match import Hierarchy, GROUPS

AUTO = re.compile(r'^(vfunc_(?:off[0-9a-f]+_)?(\d+)|Function_[0-9A-Fa-f]+(?:_\d+)?|FUN_[0-9a-f]+|thunk_\w+)$')
# the order decides: the first system that contains a class wins
SYSTEMS = [('entity', 'Entity'), ('ai', 'Ai'), ('block/state', 'States'), ('block', 'Block'), ('blockentity', 'BlockEntity'),
           ('item', 'Item'), ('worldgen', 'WorldGen'), ('world', 'World'), ('storage', 'Storage'), ('network', 'Network'),
           ('ui', 'Menus'), ('render', 'Rendering'), ('rules', 'Rules')]
# what a class extends (the top of its inheritance chain) decides the system when no tree matched
BY_ROOT = {
    'DataFix': 'storage', 'DataWalker': 'storage', 'NumericTag': 'storage', 'Reader': 'storage', 'Buffer': 'storage',
    'RenderLayer': 'render', 'BlockEntityRenderer': 'render', 'Culler': 'render', 'TextureObject': 'render', 'StateMapper': 'render',
    'AbstractSoundInstance': 'audio', 'Synth': 'audio',
    'Control': 'ai', 'EnchantmentCategory': 'item', 'LootItemFunction': 'item', 'LootItemCondition': 'item',
    'LootPoolEntry': 'item', 'WeighedRandomItem': 'item', 'ItemPropertyFunction': 'item', 'Nameable': 'item',
    'MobEffect': 'entity', 'DamageSource': 'entity', 'DragonRespawnAnimation': 'entity',
    'GameMedal::Condition': 'rules', 'GameCondition': 'rules', 'IGameRuleAttribute': 'rules', 'GameRuleSaveInterface': 'rules',
    'Scoreboard': 'rules', 'Command': 'command', 'UntypedStatTracker': 'stats', 'Stat': 'stats',
    'GenericMultiBlockThemeRuleDefinition': 'rules', 'Voteables': 'rules', 'XmlConstruct': 'platform',
}
BY_NAME = [(re.compile(p), s) for p, s in (
    (r'^(Item|Armor|Dispense|Enchant|Potion|Loot|Recipe|Dye|Food)|ItemColor|Behavior$', 'item'),
    (r'Renderer|Layer$|Model$|Particle|Texture|Sprite|Color$', 'render'),
    (r'Block|State|Property', 'block'),
    (r'Entity|Mob|Player|Damage|Attribute|Effect|Abilities|Shulker|Dragon|Arrow|Egg', 'entity'),
    (r'Sound|Audio|Music', 'audio'), (r'Stat|Achievement|Medal', 'stats'), (r'Command', 'command'),
    (r'^(AABB|Vec|Mth|Random|Pos|Direction|Rotation|Material|Boxed|Pair|Predicate)', 'util'),
    (r'Chunk|Level|Dimension|Region|Border', 'world'), (r'Packet|Connection|Socket|Network', 'network'),
    (r'Rule|Condition|Theme|Shape|Definition|Layer', 'rules'))]
PLATFORM = re.compile(r'^(C4J|C_4J|CProfile|CInput|CTelemetry|CPlatform|CConsole|CDLC|cDLC|Xbox|DLC|Console|PlatformSound|Sound|Texture|Skin|Audio)')
UI = re.compile(r'^(FJ_|fui|UI|IUI|Iggy|Screen|Gui|Tutorial)')
NOISE = [re.compile(p, re.M) for p in (
    r'^\s*/\* WARNING:[^\n]*\*/\n', r'^\s*/\* WARNING:.*?\*/\n', r'^\s*__(?:save|rest)(?:gpr|fpr)lr?_\d+\([^;]*\);\n', r'^\s*(?:\w+ = )?__rest(?:gpr|fpr)lr?_\d+\([^;]*\);\n',
    r'^\s*__(?:save|rest)(?:gpr|fpr|vmx)\w*\([^;]*\);\n', r'^\s*\w+ = \(?[^;=]*\)?__rest(?:gpr|fpr|vmx)\w*\([^;]*\);\n', r'^\s*switchD_\w+::default\([^;]*\);\n')]


def scopes(name):
    out, depth, start, i = [], 0, 0, 0
    while i < len(name):
        c = name[i]
        if c == '<': depth += 1
        elif c == '>': depth -= 1
        elif depth == 0 and name.startswith('::', i): out.append(name[start:i]); start = i + 2; i += 1
        i += 1
    out.append(name[start:])
    return out


import struct

def number(m):
    """a 64-bit hex constant that is a short decimal as a double (0x3fe3333340000000 is 0.6)"""
    raw = int(m.group(0), 16)
    value = struct.unpack('>d', raw.to_bytes(8, 'big'))[0]
    if value == 0 or not 1e-6 <= abs(value) <= 1e9:
        return m.group(0)
    as_float = struct.unpack('>f', struct.pack('>f', value))[0]          # the game works in floats
    for candidate in (as_float, value):
        text = f'{candidate:.6g}'
        if abs(float(text) - candidate) <= abs(candidate) * 1e-7:
            return text if '.' in text or 'e' in text else text + '.0'
    return m.group(0)


def literal(m):
    text = string_at(int(m.group(1), 16))
    if not text:
        return m.group(0)
    wide = len(text) < 80 and bool(re.fullmatch(r'[ -~]*', text))
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


FIELD_NAMES = {}      # class -> {offset: name}, filled by main()
HIERARCHY = None


def field_name(cls, offset):
    for c in (HIERARCHY.chain(cls) if HIERARCHY and cls in HIERARCHY.base else [cls]):
        n = FIELD_NAMES.get(c, {}).get(offset)
        if n:
            return n
    return f'field_0x{offset:x}'


def this_fields(text):
    """In a method: the receiver gets its name and typed field reads become this->field."""
    m = re.search(r'__thiscall\s+(?:\w[\w<>*:, ]*?\s+)?((?:\w|<[^>]*>|::)+?)::\w+\(', text.split('{', 1)[0]) or \
        re.search(r'__thiscall\s+((?:\w|<[^>]*>|::)+)::\w+\(', text.split('{', 1)[0])
    if not m:
        return text
    cls = m.group(1)
    cls = cls.rsplit('::', 1)[0] if text.split('{', 1)[0].count('::') and cls.endswith(text.split('(')[0].split('::')[-1]) and False else cls
    head, _, body = text.partition('{')
    head = head.replace('void *this', f'{cls} *this')
    for alias in set(re.findall(r'^\s*(\w+) = this;', body, flags=re.M)):
        body = re.sub(rf'^[ \t]*{alias} = this;\n', '', body, flags=re.M)
        body = re.sub(rf'^[ \t]*(?:int|uint|undefined4|undefined8|longlong|\w+ \*) {alias};\n', '', body, flags=re.M)
        body = re.sub(rf'\b{alias}\b', 'this', body)
    def access(m):
        return f'this->{field_name(cls, int(m.group(1), 16))}'
    body = re.sub(r'\*\(\w+(?: \w+)? \*+\)\(this \+ (0x[0-9a-f]+)\)', access, body)
    return head + '{' + body


def clean(text):
    for rx in NOISE:
        text = rx.sub('', text)
    text = re.sub(r'0xffffffff(82[0-9a-f]{6})\b', literal, text)
    # wcslen + assign of a literal is just a string construction
    text = re.sub(r'(\w+) = wcslen\(("[^"\n]*")\);\n(\s*)std::wstring::assign\((\w+),\2,\1\);',
                  r'std::wstring::wstring(\4,\2);', text)
    # the receiver: a variable assigned from the register-save helper is `this`
    if re.search(r'__thiscall\s+\w[\w<>*:, ]*::\w+\(', text.split('{', 1)[0]):
        text = re.sub(r'^(\s*)(\w+) = (?:\([^)]*\))?__save(?:gpr|fpr)lr?_\d+\([^;]*\);', r'\1\2 = this;', text, flags=re.M)
        head, _, rest = text.partition('{')
        if 'this' in rest and not re.search(r'\bthis\b', head):
            head = re.sub(r'\((undefined8|undefined4|int|longlong) param_1(,|\))', lambda m: '(void *this' + m.group(2), head, count=1) if 'param_1' not in rest or ' = this;' in rest else head
        text = head + '{' + rest
    else:
        text = re.sub(r'^\s*(?:\w+ = )?(?:\([^)]*\))?__save(?:gpr|fpr)lr?_\d+\([^;]*\);\n', '', text, flags=re.M)
    text = re.sub(r'\b0x[34][0-9a-f]{15}\b|\b0xb[f][0-9a-f]{14}\b|\b0xc0[0-9a-f]{14}\b', number, text)
    # calls whose decompiled arguments lead with floats show the receiver last: Entity::setSize((Entity *)0.6,1.7,this)
    text = re.sub(r'\b(\w+)::(\w+)\(\((?:\w+) \*\)(-?\d[\d.e+-]*),([^;()]*?),(this|\w+Var\d+|param_\d+)\);', r'\5->\1::\2(\3,\4);', text)
    text = re.sub(r'\b(\w+)::(\w+)\(\((?:\w+) \*\)(-?\d[\d.e+-]*),(this|\w+Var\d+|param_\d+)\);', r'\4->\1::\2(\3);', text)
    # the decompiler's alias prefix: _param_2 is param_2, _pCVar2 is pCVar2
    text = this_fields(text)
    text = re.sub(r'\b_((?:p|u|i|l|d|c|b|f|s)?(?:p)?[A-Za-z]Var\d+|param_\d+|local_[0-9a-f]+)\b', r'\1', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip('\n')


def safe(name):
    return re.sub(r'[^\w.+-]+', '_', name).strip('_') or 'unnamed'


def main():
    h = Hierarchy()
    members = []
    for system, group in SYSTEMS:
        members.append((system, h.members(group)))
    def system_of(cls, short):
        for system, classes in members:
            if cls in classes:
                return system
        if UI.match(short): return 'ui'
        if PLATFORM.match(short): return 'platform'
        top = h.chain(cls)[-1] if cls in h.base else None
        if top in BY_ROOT: return BY_ROOT[top]
        if top and top.startswith('Layer'): return 'rules'
        for rx, system in BY_NAME:
            if rx.search(short): return system
        return 'misc'

    # ---- every function, grouped by file class ----
    owner_files = collections.defaultdict(list)        # (system, file class) -> [(short, address, text, full class)]
    loose = []
    names, texts = {}, {}
    for name, address, text in functions():
        a = address.lower()
        names[a] = name; texts[a] = text
    callgraph = json.load(open(os.path.join(WORK, 'callgraph.json')))
    for a, name in names.items():
        parts = scopes(name)
        if library(a):
            continue
        if len(parts) < 2 or parts[0] in ('std', 'stdext', '_') or parts[0].startswith('switchD'):
            if len(parts) >= 2 and parts[0] in ('std', 'stdext'):
                continue
            loose.append(a)
            continue
        if parts[0] == 'local_classes' and len(parts) > 2: parts = parts[1:]
        full = '::'.join(parts[:-1]); top = re.sub(r'<.*', '', parts[0])
        system = system_of(parts[0] if parts[0] in h.base else full if full in h.base else parts[0], top)
        owner_files[system, top].append((parts[-1], a, full))

    # ---- loose functions: with the class whose code is the only caller, else by dominant caller ----
    file_of = {}                                        # address -> (system, class)
    for (system, top), rows in owner_files.items():
        for _, a, _ in rows: file_of[a] = (system, top)
    placed = collections.defaultdict(list); leftover = []
    for a in loose:
        callers = [c for c in callgraph.get(a, []) if c in file_of]
        if callers:
            count = collections.Counter(file_of[c] for c in callers)
            target, n = count.most_common(1)[0]
            if n / len(callers) >= 0.6:
                placed[target].append(a); continue
        leftover.append(a)

    # ---- symbols for the file headers ----
    global HIERARCHY
    HIERARCHY = h
    fields = collections.defaultdict(list)
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_fields.tsv')):
        p = line.rstrip('\n').split('\t')
        if len(p) == 3 and not line.startswith('#'): fields[p[0]].append((int(p[1], 16), p[2]))
    for cls_, rows_ in fields.items():
        FIELD_NAMES[cls_] = {o: n for o, n in rows_}
    slots = collections.defaultdict(dict)
    for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 3 and p[1].isdigit() and not line.startswith('#'): slots[p[0]][int(p[1])] = p[2]

    out = os.path.join(WORK, 'src')
    import shutil
    if os.path.isdir(out):
        for e in os.listdir(out):
            if e != '.git': shutil.rmtree(os.path.join(out, e)) if os.path.isdir(os.path.join(out, e)) else os.remove(os.path.join(out, e))
    os.makedirs(out, exist_ok=True)
    index = collections.defaultdict(list)

    def order(row):
        short, a, full = row
        named = not AUTO.match(short)
        ctor = short.lstrip('~') == scopes(full)[-1].split('<')[0] or short.endswith('_deleting')
        m = AUTO.match(short)
        slot = int(m.group(2)) if m and m.group(2) else 9999
        return (0 if ctor else 1 if named else 2, slot if not named else 0, short, a)

    def body(a):
        t = texts[a]
        return f'// @ {a.upper()}\n' + clean(t)

    for (system, top), rows in sorted(owner_files.items()):
        rows.sort(key=order)
        fulls = sorted({r[2] for r in rows})
        bases = []
        for f in fulls[:1]:
            bases = sorted({b for b in (h.base.get(f), ) if b})
        lines = [f'// {top}  ({system})', '//']
        if bases: lines.append(f'// Extends: {", ".join(bases)}')
        if len(fulls) > 1: lines.append(f'// Contains: {len(fulls)} classes ({", ".join(fulls[:6])}{", ..." if len(fulls) > 6 else ""})')
        fl = sorted(fields.get(top, []))
        if fl: lines += ['// Fields:'] + [f'//   +0x{o:x}  {n}' for o, n in fl]
        sl = sorted(slots.get(top, {}).items())
        if sl: lines += ['// Virtual methods introduced or named here:'] + [f'//   slot {s:<4} {n}' for s, n in sl]
        named = sum(1 for r in rows if not AUTO.match(r[0]))
        lines += [f'// {len(rows)} functions, {named} named', '']
        section = None
        for short, a, full in rows:
            kind = 'named' if not AUTO.match(short) else 'unnamed'
            if kind != section and kind == 'unnamed':
                lines += ['', '// ' + '-' * 70, '// Not yet named', '// ' + '-' * 70, '']
            section = kind
            lines += [body(a), '']
        if placed.get((system, top)):
            lines += ['', '// ' + '-' * 70, f'// Helper functions called only from {top}', '// ' + '-' * 70, '']
            for a in sorted(placed[system, top]): lines += [body(a), '']
        if system == 'ui':
            chain_top = h.chain(fulls[0])[-1] if fulls[0] in h.base else ''
            sub = ('scenes' if chain_top == 'UIScene' else 'controls' if chain_top == 'UIControl' else 'flash' if re.match(r'^(FJ_|fui)', top) or chain_top in ('FJ_FuiNode', 'fuiRenderNode', 'fuiFontSet')
                   else 'tutorial' if 'Tutorial' in top else 'containers' if chain_top in ('AbstractContainerMenu', 'Slot') else 'other')
            system_dir = f'ui/{sub}'
        else:
            system_dir = system
        folder = os.path.join(out, system_dir); os.makedirs(folder, exist_ok=True)
        fname = safe(top) + '.c'
        open(os.path.join(folder, fname), 'w').write('\n'.join(lines).rstrip('\n') + '\n')
        index[system_dir].append((top, len(rows), named, len(placed.get((system, top), []))))

    # ---- what is left: loose functions without an owner, and libraries ----
    side = collections.defaultdict(list)
    for a in leftover: side['unsorted/shared_helpers.c'].append(a)
    for a, name in names.items():
        if library(a): side['library/platform_and_middleware.c'].append(a)
        elif scopes(name)[0] in ('std', 'stdext'): side['library/std_library.c'].append(a)
    for path, addrs in side.items():
        os.makedirs(os.path.join(out, os.path.dirname(path)), exist_ok=True)
        with open(os.path.join(out, path), 'w') as f:
            f.write(f'// {os.path.basename(path)}: {len(addrs)} functions, by address\n\n')
            for a in sorted(addrs): f.write(body(a) + '\n\n')
        index[os.path.dirname(path)].append((os.path.basename(path), len(addrs), 0, 0))

    # ---- indexes ----
    total = sum(r[1] for rows in index.values() for r in rows)
    readme = ['# Minecraft: Xbox 360 Edition, TU75: decompiled source, organised', '',
              'Generated from the decompilation by tools/export/build_tree.py. Names come from the symbol',
              'database; function bodies are decompiler output, so they stay approximate. Files are by class.', '',
              '| Folder | Classes | Functions | Named |', '|---|---|---|---|']
    for system in sorted(index):
        rows = sorted(index[system]); n = sum(r[1] for r in rows); nm = sum(r[2] for r in rows)
        readme.append(f'| [{system}/]({system}/INDEX.md) | {len(rows)} | {n:,} | {nm:,} |')
        with open(os.path.join(out, system, 'INDEX.md'), 'w') as f:
            f.write(f'# {system}\n\n| File | Functions | Named | Helpers |\n|---|---|---|---|\n')
            f.writelines(f'| [{t}]({safe(t) + ("" if t.endswith(".c") else ".c")}) | {n} | {nm} | {hp} |\n' for t, n, nm, hp in rows)
    open(os.path.join(out, 'README.md'), 'w').write('\n'.join(readme) + '\n')
    files = sum(len(r) for r in index.values())
    print(f'{total:,} functions in {files} files under {out}')
    for system in sorted(index): print(f'  {system:<14} {len(index[system]):5} files')


if __name__ == '__main__':
    main()
