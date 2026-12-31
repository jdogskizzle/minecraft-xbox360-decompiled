#!/usr/bin/env python3
"""Connects the rewritten game source to the running game.

The source (work/game: headers/ and src/, same folders in both; see tools/rewrite/layout.py) is plain C++: classes with methods,
no addresses and no hooks. This tool reads the class declarations and writes the glue:

  * a method defined in a .cpp ("rewritten") replaces the game's own function: the glue hooks the
    function that sits in that class's vtable slot (or has that name), checks the new body against the
    game's result, and uses it once the class is switched live (see runtime/sdk.cpp)
  * a method only declared in a header still runs the game's code: the glue defines it as a call
    into the game, by virtual slot when it is virtual (so overrides still apply) and by address otherwise

Addresses come from the executable's vtables and the symbol database; none are written by hand.
A comment `// slot N` after a declaration names a slot the symbol database does not know yet.

    bind.py GAME_DIR OUTPUT_DIR [STAGED_DIR]

OUTPUT_DIR gets one file per class (glue_<Class>.cpp: the calls into the game and the hooks of that class), so that
changing one class only recompiles that class's glue; a file is only written when its text changed."""
import glob, os, re, shutil, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import ROOT, WORK, functions
from match import Hierarchy

CLASS = re.compile(r'^class\s+(\w+)\s*(?::\s*public\s+(\w+))?\s*\{(.*?)^\};', re.M | re.S)
TEMPLATE = re.compile(r'^template <class (\w+)>\s*class\s+(\w+)[^;{]*\{(.*?)^\};', re.M | re.S)
KIND = re.compile(r'^struct (\w+) \{ *// instance ([^\n]+)\n(.*?)^\};', re.M | re.S)
METHOD = re.compile(r'^\s*([\w:*&<> ]+?)\s+(\w+)\(([^)]*)\)\s*;(?:[ \t]*//[ \t]*(.*))?', re.M)


FIXTURE = re.compile(r'\b(list|table|image|ring|definition|number|lists|combinations|object|level|place|grid|bounds|material) at 0x([0-9A-Fa-f]+)(?: of argument (\d))?')


def fixtures(key, *notes):
    """The harness's data for one method, from the `test fixture:` comments of its class and of itself (see Fixture in harness.h)"""
    out = []
    for note in notes:
        for part in re.findall(r'test fixture: *([^\n]*)', note):
            for kind, offset, argument in FIXTURE.findall(part):
                out.append(f'static const int fixture_{key}_{argument or "self"}_{offset} = (::mcx::harness::declareFixture(0x{key}, {argument or -1}, 0x{offset}, ::mcx::harness::Fixture::{kind.capitalize()}), 0);')
    return out


def parse_params(text):
    out = []
    for part in [p.strip() for p in text.split(',') if p.strip() and p.strip() != 'void']:
        m = re.match(r'(.+?)\s*(\w+)$', part)
        out.append((m.group(1).strip(), m.group(2)))
    return out


TEXT_TYPE = 'std::basic_string<wchar_t,std::char_traits<wchar_t>,std::allocator<wchar_t>>'


def identifier(name):
    """a class of the game as the name of a class of this source: Outer::Inner is OuterInner"""
    name = name.replace('DataItem_Impl<BlockPos*>', 'DataItem_ImplBlockPosPointer').replace(TEXT_TYPE, 'WideString').removeprefix('local_classes::')
    return re.sub(r'\W+', '', re.sub(r'<(\w)', lambda m: m[1].upper(), name))


class Binder:
    """Finds the virtual slot and the address of a class's own implementation of a method."""

    def __init__(self, declared_bases):
        self.declared = declared_bases
        self.h = Hierarchy()
        self.image = open(os.path.join(WORK, 'default_tu75.exe'), 'rb').read()
        self.vtable = {}
        self.secondary = {}                            # (class, offset of a second base) -> that base's vtable in the class
        for line in open(os.path.join(WORK, 'rtti_classes.tsv')):
            p = line.rstrip('\n').split('\t')
            if p[0] == 'class': continue
            if p[3] == '0': self.vtable[p[0]] = int(p[2], 16)
            else: self.secondary[p[0], int(p[3], 16)] = int(p[2], 16)
        for name in [n for n in self.vtable if '::' in n]:        # a class inside another is declared by its own name
            self.vtable.setdefault(re.sub(r'^(?:\w+::)+', '', name), self.vtable[name])
        for name, offset in [k for k in self.secondary if '::' in k[0]]:
            self.secondary.setdefault((name.split('::')[-1], offset), self.secondary[name, offset])
        for name in list(self.vtable): self.vtable.setdefault(identifier(name), self.vtable[name])          # Outer::Inner is OuterInner in this source
        for name, offset in list(self.secondary): self.secondary.setdefault((identifier(name), offset), self.secondary[name, offset])
        self.slot_rows = {}                            # (class, name) -> slot
        for line in open(os.path.join(ROOT, 'symbols', 'tu75_vslots.tsv')):
            p = line.rstrip('\n').split('\t')
            if not line.startswith('#') and len(p) >= 3 and p[1].isdigit():
                self.slot_rows.setdefault((p[0], p[2]), set()).add(int(p[1]))
        self.by_name = {}
        for name, address, _ in functions():
            self.by_name.setdefault(name, []).append(address.upper())
        # names given since the last decompilation: the symbol database wins
        named = {}                                     # address -> the names it has
        for name, found in self.by_name.items():
            for address in found: named.setdefault(address, []).append(name)
        for line in open(os.path.join(ROOT, 'symbols', 'tu75.tsv')):
            p = line.rstrip('\n').split('\t')
            if not line.startswith('#') and len(p) >= 3 and p[1] == 'func':
                address = p[0].upper()
                for name in named.get(address, ()):
                    if name != p[2] and address in self.by_name[name]: self.by_name[name].remove(address)
                named[address] = [p[2]]
                self.by_name.setdefault(p[2], [])
                if address not in self.by_name[p[2]]: self.by_name[p[2]].append(address)

    def chain(self, c):
        out = []
        while c and c not in out:
            out.append(c)
            c = self.declared[c] if c in self.declared else self.h.base.get(c)
        return out

    def slot_of(self, cls, method):
        """(introducing class, slot) when the name is a virtual method of cls, else None; ValueError if unclear"""
        found = {(c, s) for c in self.chain(cls) for s in self.slot_rows.get((c, method), ())}
        if len(found) > 1: raise ValueError(f'{cls}::{method} could be several slots {sorted(found)}')
        return found.pop() if found else None

    def entry(self, cls, slot):
        base = self.vtable.get(cls)
        if base is None: raise ValueError(f'{cls} has no vtable')
        return f'{struct.unpack_from(">I", self.image, base - 0x82000000 + 4 * slot)[0]:08X}'

    def secondary_entry(self, cls, offset, slot):
        base = self.secondary.get((cls, offset))
        if base is None: raise SystemExit(f'{cls} has no second base at 0x{offset:X}')
        return f'{struct.unpack_from(">I", self.image, base - 0x82000000 + 4 * slot)[0]:08X}'

    def resolve(self, cls, method, comment):
        """-> (slot or None, introducing class or None, address of cls's own implementation)"""
        slot = int(comment) if comment else None
        introducer = cls if comment else None
        if slot is None:
            try:
                found = self.slot_of(cls, method)
            except ValueError as e:
                raise SystemExit(f'{e}; add // slot N')
            if found: introducer, slot = found
        if slot is not None:
            return slot, introducer, self.entry(cls, slot)
        found = self.by_name.get(f'{cls}::{method}', [])
        if len(found) != 1: raise SystemExit(f'{cls}::{method}: {len(found)} functions with that name in the game')
        return None, None, found[0]


def stage(game, staged, virtual):
    """Copies the game source to `staged`, renaming the bodies of rewritten virtual methods to name_ (and declaring
    that name next to the original declaration). The name in the source then always dispatches through the object's
    vtable (the generated stub), and the generated hooks run the body under its new name."""
    final, staged = staged, staged.rstrip('/') + '.new'
    shutil.rmtree(staged, ignore_errors=True)
    shutil.copytree(game, staged, ignore=shutil.ignore_patterns('.git'))
    by_class = {}
    for cls, name in virtual: by_class.setdefault(cls, set()).add(name)
    for path in glob.glob(os.path.join(staged, '**', '*.cpp'), recursive=True):
        text = open(path).read(); new = text
        new = re.sub(r'^([\w:*&<> ]+?\s+)(\w+)::(\w+)\(', lambda d: f'{d.group(1)}{d.group(2)}::{d.group(3)}_(' if d.group(3) in by_class.get(d.group(2), ()) else d.group(0), new, flags=re.M)
        if new != text: open(path, 'w').write(new)
    for path in glob.glob(os.path.join(staged, '**', '*.h'), recursive=True):
        text = open(path).read()
        def edit(m):
            names = by_class.get(m.group(1), ())
            body = re.sub(r'^(\s*)([\w:*&<> ]+?)\s+(\w+)\(([^)]*)\)\s*;[^\n]*$',
                          lambda d: d.group(0) + (f'\n{d.group(1)}{d.group(2)} {d.group(3)}_({d.group(4)});' if d.group(3) in names else ''), m.group(3), flags=re.M)
            return m.string[m.start():m.start(3)] + body + m.string[m.end(3):m.end()]
        new = CLASS.sub(edit, text)
        if new != text: open(path, 'w').write(new)
    sync_tree(staged, final)


def template_glue(binder, headers, sources, root):
    """Binds the classes the game has once for every type (`template <class Kind> class X`): {class: (header, stubs, hooks)}.

    An instance is a `struct Kind { // instance <the game's type>` of any header, when the game has a table for X<that type>.
    A method's address is that of its slot in the instance's table, or a constant of the kind (`// address Kind::destroy`).
    Instances that share a function (the linker merged them) are hooked once, for the first of them."""
    texts = {h: open(h).read() for h in headers}
    kinds = []
    for text in texts.values():
        space = re.search(r'^namespace (\w+) \{', text, re.M)
        for m in KIND.finditer(text):
            constants = dict(re.findall(r'constexpr uint32_t (\w+) = 0x([0-9A-Fa-f]{8});', m.group(3)))
            kinds.append((m.group(1), (space.group(1) + '::' if space else '') + m.group(1), m.group(2).strip(), constants))
    out, hooked = {}, {binder.by_name['Function_82B8F2E0'][0]} if 'Function_82B8F2E0' in binder.by_name else set()      # the function of every pure virtual method
    everything = ''.join(sources.values())
    for header, text in texts.items():
        for m in TEMPLATE.finditer(text):
            parameter, cls = m.group(1), m.group(2)
            hooks = out.setdefault(cls, (os.path.relpath(header, root), []))[1]
            for r in METHOD.finditer(m.group(3)):
                ret, name, note = r.group(1).strip(), r.group(2), r.group(4) or ''
                if re.match(r'new\b', note.strip()) or name.startswith('GAME_') or ret.endswith(':'): continue
                params = parse_params(r.group(3))
                static = ret.startswith('static ')
                ret = ret[7:].strip() if static else ret
                slot, constant = re.search(r'\bslot (\d+)', note), re.search(rf'\baddress {parameter}::(\w+)', note)
                if not slot and not constant: raise SystemExit(f'{cls}<>::{name}: needs // slot N or // address {parameter}::name')
                if not re.search(rf'\b{cls}<{parameter}>::{name}\(', everything): raise SystemExit(f'{cls}<>::{name} is declared but has no body')
                for kind, qualified, game, constants in kinds:
                    table = binder.vtable.get(f'{cls}<{game}>')
                    if not table and not (constant and 'test fixture' in note): continue      # functions of a kind, of no class with a table
                    if constant and constant.group(1) not in constants: continue
                    address = constants[constant.group(1)].upper() if constant else binder.entry(f'{cls}<{game}>', int(slot.group(1)))
                    if address in hooked: continue
                    hooked.add(address)
                    self_t, fn = f'{cls}<{qualified}>', f'{cls}_{kind}_{name}'
                    title = f'{cls}::{name}<{kind}>'
                    first = params[:1] if 'result first' in note else []
                    rest = params[1:] if first else params
                    if static: before, call = params, f'{self_t}::{name}({", ".join(n for _, n in params)})'
                    else:
                        before = first + [(self_t + '*', 'self')] + rest
                        call = f'self->{name}({", ".join(n for _, n in params)})'
                    names = ', '.join(n for _, n in before)
                    hooks.append(f'constexpr Function<0x{address}, {ret}({", ".join(t for t, _ in before)})> {fn}{{}};')
                    hooks.append(f'MCX_OVERRIDE(mod_{cls}, {address}, {fn}, ({", ".join(f"{t} {n}" for t, n in before)})) {{')
                    if ret == 'void': hooks += [f'    if (!mod_{cls}.live()) return {fn}.original({names});', f'    MCX_RAN(mod_{cls}, "{title}");', f'    {call};', '}']
                    else: hooks += [f'    return MCX_CHECK(mod_{cls}, {fn}.original({names}), {call});', '}']
                    target, original = f'&{self_t}::{name}', fn
                    if static:                                  # the harness sees it as a method whose object is the first argument
                        others = params[1:]
                        first_argument = f'fromAddress<{params[0][0][:-1]}>(toAddress(this))' if params[0][0].endswith('*') else 'toAddress(this)'
                        hooks.append(f'struct {fn}_as_method : {self_t} {{ {ret} call({", ".join(f"{t} {n}" for t, n in others)}) {{ return {self_t}::{name}({", ".join([first_argument] + [n for _, n in others])}); }} }};')
                        hooks.append(f'constexpr Function<0x{address}, {ret}({", ".join([self_t + "*"] + [t for t, _ in others])})> {fn}_method{{}};')
                        original, target = f'{fn}_method', f'static_cast<{ret} ({self_t}::*)({", ".join(t for t, _ in others)})>(&{fn}_as_method::call)'
                    key = address if 'test fixture' in note else f'{table:08X}'
                    made = fixtures(key, re.sub(METHOD, '', m.group(3)), note)
                    hooks += [h for h in made if h not in hooks]
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addMethod("{title}", 0x{key}, -1, {original}, {target}), 0);')
                    hooks.append('')
    return out


def sync_tree(source, target):
    """Makes `target` match `source`, touching only the files whose text differs, so that the compiler's
    dependency check sees what really changed. `source` is removed afterwards."""
    wanted = set()
    for folder, _, names in os.walk(source):
        for name in names:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, source)
            wanted.add(rel)
            dest = os.path.join(target, rel)
            if os.path.exists(dest) and open(path, 'rb').read() == open(dest, 'rb').read(): continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(path, dest)
    for folder, _, names in os.walk(target):
        for name in names:
            path = os.path.join(folder, name)
            if os.path.relpath(path, target) not in wanted: os.remove(path)
    shutil.rmtree(source, ignore_errors=True)


def switched(path, text):
    """for finding the method behind a fault: with MCX_BIND_SWITCH=<class>, each method of that class is live only when its
    address lies in MCX_MOD_SWITCH=<first>-<last>, and with MCX_MOD_SWITCH_TRACE=1 the calls with floating-point arguments on
    objects that were pushed sideways are printed"""
    cls = os.environ.get('MCX_BIND_SWITCH')
    if not cls or os.path.basename(path) != f'glue_{cls}.cpp': return text
    helper = '''
#include <cstdlib>
#include <set>
#include <mutex>
static bool switchedOn(uint32_t address) {
    static const char* range = std::getenv("MCX_MOD_SWITCH");
    static const uint32_t first = range ? std::strtoul(range, nullptr, 16) : 0;
    static const uint32_t last = range && std::strchr(range, '-') ? std::strtoul(std::strchr(range, '-') + 1, nullptr, 16) : 0xFFFFFFFF;
    return address >= first && address <= last;
}
static void printValues(const char* name, const void* self, std::initializer_list<double> values) {
    static const bool on = std::getenv("MCX_MOD_SWITCH_TRACE") != nullptr;
    if (!on) return;
    static std::mutex lock; static std::set<const void*> pushed;
    std::lock_guard guard(lock);
    if (std::strstr(name, "moveRelative") && *values.begin() != 0) pushed.insert(self);
    if (!pushed.count(self)) return;
    std::string line = std::string("call ") + name + " " + std::to_string(toAddress(self));
    for (double v : values) line += " " + std::to_string(v);
    std::fprintf(stderr, "%s\\n", line.c_str());
}
template <class... A> static void printCall(const char* name, const void* self, A... arguments) { printValues(name, self, {double(arguments)...}); }
'''
    first = text.index('using namespace mcx;\n') + len('using namespace mcx;\n')
    blocks = re.split(r'(?=^MCX_OVERRIDE\()', text[:first] + helper + text[first:], flags=re.M)
    for i, block in enumerate(blocks):
        m = re.match(r'MCX_OVERRIDE\(mod_\w+, ([0-9A-F]{8}), (\w+), \((.*?)\)\) \{\n', block)
        if not m: continue
        numbers = [a.split()[-1] for a in m[3].split(',') if re.match(r'\s*(double|float) ', a)]
        block = block.replace(f'!mod_{cls}.live()', f'!(mod_{cls}.live() && switchedOn(0x{m[1]}))', 1)
        block = re.sub(rf'MCX_CHECK\(mod_{cls}, (.*), (self->.*)\);\n', rf'(mod_{cls}.live() && switchedOn(0x{m[1]})) ? (\2) : (\1);\n', block, count=1)
        if numbers and 'self' in m[3]: block = block.replace(m[0], m[0] + f'    printCall("{m[2]}", self, {", ".join(numbers)});\n', 1)
        blocks[i] = block
    return ''.join(blocks)


def replaced_by_runtime():
    """addresses of the functions that the PC runtime itself replaces: their rewrites stand behind it"""
    out = set()
    for path in glob.glob(os.path.join(ROOT, 'runtime', '*.*')):
        out |= set(re.findall(r'^(?:MCX_HOOK\(|RENDER_SLOT\(\d+, |MCX_OVERRIDE\(\w+, )([0-9A-F]{8})\b', open(path).read(), re.M))
    return out


def main():
    taken = replaced_by_runtime()
    game, output = sys.argv[1], sys.argv[2]
    staged = sys.argv[3] if len(sys.argv) > 3 else None
    root = os.path.join(game, 'headers') if os.path.isdir(os.path.join(game, 'headers')) else game      # includes are relative to this
    headers = sorted(glob.glob(os.path.join(root, '**', '*.h'), recursive=True))
    sources = {p: open(p).read() for p in glob.glob(os.path.join(game, '**', '*.cpp'), recursive=True)}
    defined = set()
    for text in sources.values():
        for m in re.finditer(r'^[\w:*&<> ]+?\s+(\w+)::(\w+)\([^)]*\)\s*(?:const\s*)?\{', text, re.M):
            defined.add((m.group(1), m.group(2)))

    shaped = {}                                    # name -> the data its tests need
    classes = {}                                   # name -> (base, [(ret, name, params, slot comment)])
    mocked = []                                     # addresses of the methods marked `test mocked`
    for header in headers:
        text = re.sub(r'/\*.*?\*/', '', open(header).read(), flags=re.S)
        for m in CLASS.finditer(text):
            if re.match(r' *// new\b', m.group(3)): continue             # a helper class of this source, not one of the game's
            methods = []
            for r in METHOD.finditer(m.group(3)):
                note = r.group(4) or ''
                slot = re.search(r'\bslot (\d+)', note)
                hint = re.search(r'\baddress ([0-9A-Fa-f]{8})\b', note)       # a function without a name in the symbol database
                ctor = re.search(r'\bconstructor\b.*?\bsize (\d+)', note)         # a factory: allocate that many bytes, then run the game's constructor
                second = re.search(r'\bbase 0x([0-9A-Fa-f]+)', note)          # a method of a second base class, at this offset in the object
                result_first = 'result first' in note                          # the first parameter is the address the game writes a returned structure to
                if re.match(r'new\b', note.strip()): continue        # new code, not the game's: no binding
                if 'test mocked' in note: mocked.append(hint.group(1))
                if r.group(1).strip().endswith(':') or r.group(2).startswith('GAME_'): continue   # an access label or a layout macro
                methods.append((r.group(1).strip(), r.group(2), parse_params(r.group(3)), slot.group(1) if slot else None, hint.group(1).upper() if hint else None, result_first, int(ctor.group(1)) if ctor else None, int(second.group(1), 16) if second else 0))
            classes[m.group(1)] = (m.group(2), methods, os.path.relpath(header, root))
            shaped[m.group(1)] = '\n'.join(re.findall(r'^ *// (test fixture:[^\n]*)', m.group(3), re.M))

    binder = Binder({c: v[0] for c, v in classes.items()})
    resolve = binder.resolve
    # methods that are virtual in the game and have a body here: that body is compiled as name_ (see stage)
    virtual = set()
    for cls, (base, methods, _) in classes.items():
        for ret, name, params, comment, hint, rfirst, csize, offset in methods:
            if (cls, name) in defined and not ret.startswith('static ') and not hint and (offset or resolve(cls, name, comment)[0] is not None):
                virtual.add((cls, name))
    if staged: stage(game, staged, virtual)
    out = ['// Generated by tools/bind/bind.py from the class headers in work/game/headers. Do not edit.', '#include <mcx/sdk.h>', '#include <mcx/game/String.h>', '#include <mcx/harness.h>']
    out += [f'#include "{info[2]}"' for info in classes.values()] if False else [f'#include "{os.path.relpath(p, root)}"' for p in headers]
    out += ['', 'using namespace mcx;', '']
    switches = set()
    per_class = {}                                  # class -> (stubs, hooks): each class gets a file of its own
    for cls, (base, methods, _) in classes.items():
        stubs, hooks = per_class.setdefault(cls, ([], []))
        for ret, name, params, comment, hint, rfirst, csize, offset in methods:
            static = ret.startswith('static ')
            ret = ret[7:].strip() if static else ret
            if csize:                                              # Goal::create(...): new + the game's constructor
                found = binder.by_name.get(f'{cls}::{cls}', [])
                if len(found) != 1 and not hint: raise SystemExit(f'{cls}: {len(found)} constructors in the game; add // constructor size N, address XXXXXXXX')
                ctor_address = hint or found[0]
                new_address = binder.by_name['operator_new'][0]
                ret_t = ret
                sig = ', '.join(f'{t} {n}' for t, n in params)
                types = ''.join(f', {t}' for t, _ in params); args = ''.join(f', {n}' for _, n in params)
                stubs.append(f'{ret_t} {cls}::{name}({sig}) {{ uint32_t memory = Function<0x{new_address}, uint32_t(uint32_t)>{{}}({csize}); if (!memory) return nullptr; '
                             f'constexpr Function<0x{ctor_address}, {ret_t}({cls}*{types})> constructor{{}}; return constructor(fromAddress<{cls}>(memory){args}); }}')
                continue
            if offset:
                if comment is None: raise SystemExit(f'{cls}::{name}: a method of a second base needs // base 0x.., slot N')
                slot, introducer, address = int(comment), cls, binder.secondary_entry(cls, offset, int(comment))
            else:
                slot, introducer, address = (None, None, hint) if hint else resolve(cls, name, comment)
            # which override is running: slots of a second base are kept apart from the primary ones
            scope_key = None if slot is None else slot + offset * 16
            sig = ', '.join(f'{t} {n}' for t, n in params)
            text = [(t, n) for t, n in params if t.replace(' ', '') != 'constchar*']
            args = ''.join(f', {n}' if t.replace(' ', '') != 'constchar*' else f', tmp_{n}.get()' for t, n in params)
            types = ''.join(f', {t}' if t.replace(' ', '') != 'constchar*' else ', mcx::game::WString*' for t, _ in params)
            temps = ''.join(f'mcx::game::TempString tmp_{n}({n}); ' for t, n in params if t.replace(' ', '') == 'constchar*')
            fn = f'{cls}_{name}'
            if static:                                                # a function that belongs to the class but has no object
                types_s = ', '.join(t for t, _ in params).replace('const char*', 'mcx::game::WString*')
                args_s = ', '.join(f'tmp_{n}.get()' if t.replace(' ', '') == 'constchar*' else n for t, n in params)
                if (cls, name) not in defined:
                    stubs.append(f'{ret} {cls}::{name}({sig}) {{ {temps}constexpr Function<0x{address}, {ret}({types_s})> f{{}}; return f({args_s}); }}')
                    continue
                # a rewritten static function replaces the game's. The harness only calls methods, so it sees it as a
                # method whose object is the first argument (which has to be a pointer)
                switches.add(cls)
                call = f'{cls}::{name}({", ".join(n for _, n in params)})'
                orig = f'{fn}.original({", ".join(n for _, n in params)})'
                hooks.append(f'constexpr Function<0x{address}, {ret}({types_s})> {fn}{{}};')
                hooks.append(f'MCX_OVERRIDE(mod_{cls}, {address}, {fn}, ({sig})) {{')
                if ret == 'void': hooks += [f'    if (!mod_{cls}.live()) return {orig};', f'    MCX_RAN(mod_{cls}, "{cls}::{name}");', f'    {call};', '}']
                else: hooks += [f'    return MCX_CHECK(mod_{cls}, {orig}, {call});', '}']
                vt = binder.vtable.get(cls) or int(address, 16)          # a class without a table: any known word will do where it would be
                if vt and shaped[cls]: hooks += [h for h in fixtures(f'{vt:08X}', shaped[cls]) if h not in hooks]
                single = len(params) == 1 and params[0][0] in ('int32_t', 'uint32_t') and ret in ('int32_t', 'uint32_t', 'bool')
                if vt and not single and (not params or params[0][0].endswith('*') or params[0][0] in ('int32_t', 'uint32_t')):          # (a number: the object's address serves)
                    first, rest = params[0][0] if params else None, params[1:]
                    member = f'{ret} call({", ".join(f"{t} {n}" for t, n in rest)}) {{ return {cls}::{name}({", ".join(([f"fromAddress<{first[:-1]}>(toAddress(this))" if first.endswith("*") else "toAddress(this)"] if first else []) + [n for _, n in rest])}); }}'
                    hooks.append(f'struct {fn}_as_method : {cls} {{ {member} }};')
                    hooks.append(f'constexpr Function<0x{address}, {ret}({cls}*{"".join(f", {t}" for t, _ in rest)})> {fn}_method{{}};')
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addMethod("{cls}::{name}", 0x{vt:08X}, -1, {fn}_method, static_cast<{ret} ({cls}::*)({", ".join(t for t, _ in rest)})>(&{fn}_as_method::call)), 0);')
                elif vt and params and all(t in ('double', 'float') for t, _ in params):          # numbers have registers of their own: an object before them changes nothing
                    hooks.append(f'struct {fn}_as_method : {cls} {{ {ret} call({sig}) {{ return {cls}::{name}({", ".join(n for _, n in params)}); }} }};')
                    hooks.append(f'constexpr Function<0x{address}, {ret}({cls}*, {types_s})> {fn}_method{{}};')
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addMethod("{cls}::{name}", 0x{vt:08X}, -1, {fn}_method, static_cast<{ret} ({cls}::*)({types_s})>(&{fn}_as_method::call)), 0);')
                elif vt and single:
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addStatic("{cls}::{name}", {fn}, &{cls}::{name}), 0);')
                elif vt and params and params[0][0] in ('int64_t', 'uint64_t'):
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addFree<{cls}>("{cls}::{name}", 0x{vt:08X}, {fn}, &{cls}::{name}), 0);')
                else: hooks.append(f'static const int harness_{address} = (::mcx::harness::addUntested("{cls}::{name}"), 0);')
                hooks.append('')
                continue
            direct = f'constexpr Function<0x{address}, {ret}({cls}*{types})> f{{}}; return f(this{args});'
            call_vt = f'vcall<{ret}>(this, {slot}{args})'
            if offset:                                          # the game's functions take a pointer to the second base inside the object
                shifted = f'reinterpret_cast<{cls}*>(reinterpret_cast<uint8_t*>(this) + {offset})'
                direct = f'constexpr Function<0x{address}, {ret}({cls}*{types})> f{{}}; return f({shifted}{args});'
                call_vt = f'vcall<{ret}>({shifted}, {slot}{args})'
            if rfirst:                                           # the result address goes before the object
                rest = params[1:]
                rtypes = ''.join(f', {t}' for t, _ in rest); rargs = ''.join(f', {n}' for _, n in rest)
                direct = f'constexpr Function<0x{address}, {ret}({params[0][0]}, {cls}*{rtypes})> f{{}}; return f({params[0][1]}, {shifted if offset else "this"}{rargs});'
                call_vt = f'vcallResultFirst<{ret}>({shifted if offset else "this"}, {slot}, {params[0][1]}{rargs})'
            if slot is not None:
                # A virtual method: the name always dispatches on the object, so that a call from rewritten code reaches
                # an override in a subclass. The exception is a super call, made while an override of the same method
                # is running on this object: that goes to this class's own implementation.
                stubs.append(f'{ret} {cls}::{name}({sig}) {{ {temps}if (abi::inOverride(this, {scope_key})) {{ {direct} }} return {call_vt}; }}')
            if (cls, name) in defined:
                switches.add(cls)
                body_name = f'{name}_' if slot is not None else name        # a virtual method's body is staged under another name
                if rfirst:                                      # the game passes the result address before the object
                    p0t, p0n = params[0]; rest = params[1:]
                    rtypes = ''.join(f', {t}' for t, _ in rest); rargs = ''.join(f', {n}' for _, n in rest)
                    hooks.append(f'constexpr Function<0x{address}, {ret}({p0t}, {cls}*{rtypes})> {fn}{{}};')
                    body = [f'MCX_OVERRIDE(mod_{cls}, {address}, {fn}, ({p0t} {p0n}, {cls}* {"base" if offset else "self"}{"".join(f", {t} {n}" for t, n in rest)})) {{']
                    if offset: body.append(f'    {cls}* self = reinterpret_cast<{cls}*>(reinterpret_cast<uint8_t*>(base) - {offset});')
                    call = f'self->{body_name}({p0n}{rargs})'
                    orig = f'{fn}.original({p0n}, {"base" if offset else "self"}{rargs})'
                elif offset:                                    # the hook receives the second base; the rewrite wants the object
                    hooks.append(f'constexpr Function<0x{address}, {ret}({cls}*{types})> {fn}{{}};')
                    body = [f'MCX_OVERRIDE(mod_{cls}, {address}, {fn}, ({cls}* base{"".join(f", {t} {n}" for t, n in params)})) {{',
                            f'    {cls}* self = reinterpret_cast<{cls}*>(reinterpret_cast<uint8_t*>(base) - {offset});']
                    call = f'self->{body_name}({", ".join(n for _, n in params)})'
                    orig = f'{fn}.original(base{args})'
                else:
                    hooks.append(f'constexpr Function<0x{address}, {ret}({cls}*{types})> {fn}{{}};')
                    body = [f'MCX_OVERRIDE(mod_{cls}, {address}, {fn}, ({cls}* self{"".join(f", {t} {n}" for t, n in params)})) {{']
                    call = f'self->{body_name}({", ".join(n for _, n in params)})'
                    orig = f'{fn}.original(self{args})'
                scope = f'    ::mcx::abi::OverrideScope scope_(self, {scope_key});' if slot is not None else None
                if ret == 'void':
                    body += [f'    if (!mod_{cls}.live()) return {orig};', f'    MCX_RAN(mod_{cls}, "{cls}::{name}");'] + ([scope] if scope else []) + [f'    {call};', '}']
                else:
                    body += ([scope] if scope else []) + [f'    return MCX_CHECK(mod_{cls}, {orig}, {call});', '}']
                hooks += body
                vt = binder.vtable.get(cls)
                if vt and offset:
                    hooks.append(f'static const int harness_base_{address} = (::mcx::harness::declareSecondBase(0x{vt:08X}, {offset}, 0x{binder.secondary[cls, offset]:08X}), 0);')
                if not vt: vt = int(address, 16)      # a class without virtual methods: the harness knows each method by its address
                if vt and shaped[cls]: hooks += [h for h in fixtures(f'{vt:08X}', shaped[cls]) if h not in hooks]
                if vt and 'const char*' not in sig.replace(' *', '*'):
                    hooks.append(f'static const int harness_{address} = (::mcx::harness::addMethod("{cls}::{name}", 0x{vt:08X}, {scope_key if slot is not None else -1}, {fn}, &{cls}::{body_name}{", " + str(offset) if offset else ""}), 0);')
                hooks.append('')
            elif slot is None:                                  # a non-virtual method of the game: its own implementation, called directly
                stubs.append(f'{ret} {cls}::{name}({sig}) {{ {temps}{direct} }}')
    shared = []                                     # registrations that belong to no class
    for line in open(os.path.join(ROOT, 'symbols', 'tu75.tsv')):
        p = line.split('\t')
        if len(p) >= 3 and p[1] == 'label' and p[2].startswith('EntityData::'):
            shared.append(f'static const int harness_ready_{p[0]} = (::mcx::harness::requireInitialised(0x{p[0]}), 0);')
            kind = 'DataItem_Impl<unsigned_char>' if '(byte' in line else 'DataItem_Impl<int>' if '(int' in line else None
            if kind and binder.vtable.get(kind):
                flag = 'true' if '(byte flag' in line else 'false'      # a flag only ever holds 0 or 1
                shared.append(f'static const int harness_data_{p[0]} = (::mcx::harness::declareData(0x{p[0]}, 0x{binder.vtable[kind]:08X}, {flag}), 0);')
    lists = {}                                      # lists the game fills once (BlockProperties.h): made -> its first and last address
    for text in (open(path).read() for path in headers):
        for entries, made in re.findall(r'constexpr List \w+\{0x(\w+), 0x(\w+), \d+\};', text): lists[made] = min(lists.get(made, 'F' * 8), entries)
    for made, entries in lists.items(): shared.append(f'static const int harness_once_{made} = (::mcx::harness::declareFilledOnce(0x{entries}, {int(made, 16) + 4 - int(entries, 16)}), 0);')
    for address in mocked: shared.append(f'static const int harness_mocked_{address} = (::mcx::harness::mockWhenCalled(0x{address}), 0);')
    noop = binder.by_name.get('Chicken::causeFallDamage', [None])[0]      # a game function that returns at once
    if noop: shared.append(f'static const int harness_noop = (::mcx::harness::noopFunction(0x{noop}), 0);')
    top = ['// Generated by tools/bind/bind.py from the class headers in work/game/headers. Do not edit.', '#include <mcx/sdk.h>', '#include <mcx/game/String.h>', '#include <mcx/harness.h>']
    files = {'glue_shared.cpp': '\n'.join(top + ['', 'using namespace mcx;', ''] + shared) + '\n'}
    for cls, (stubs, hooks) in per_class.items():
        if not stubs and not hooks: continue
        lines = top + [f'#include "{classes[cls][2]}"', '', 'using namespace mcx;', '']
        lines += ["// ---- the game's own code, as calls into it ----"] + stubs + ['']
        if cls in switches: lines += ['// ---- rewritten methods replace the game\'s ----', f'static const Mod mod_{cls}("rewrite_{cls}", "rewritten {cls} class");', '']
        lines += hooks
        files[f'glue_{cls}.cpp'] = '\n'.join(lines) + '\n'
    for cls, (header, hooks) in template_glue(binder, headers, sources, root).items():
        files[f'glue_{cls}.cpp'] = '\n'.join(top + [f'#include "{header}"', '', 'using namespace mcx;', '',
            f'static const Mod mod_{cls}("rewrite_{cls}", "rewritten {cls} class");', ''] + hooks) + '\n'
    os.makedirs(output, exist_ok=True)
    for name in os.listdir(output):
        if name.startswith('glue_') and name.endswith('.cpp') and name not in files: os.remove(os.path.join(output, name))
    for name, text in files.items():
        path = os.path.join(output, name)
        text = switched(path, text)
        text = re.sub(r'\bMCX_OVERRIDE(?=\(mod_\w+, ([0-9A-F]{8}),)', lambda m: m[0] + '_BEHIND' * (m[1] in taken), text)
        if 'MCX_OVERRIDE_BEHIND(' in text: text = text.replace('using namespace mcx;\n', '#include <mcx/behind.h>\n\nusing namespace mcx;\n', 1)
        if os.path.exists(path) and open(path).read() == text: continue          # unchanged: keeps its object file
        open(path, 'w').write(text)
    print(f'{len(classes)} classes, {len(defined)} rewritten methods, {sum(len(v[0]) for v in per_class.values())} calls into the game -> {output}')


if __name__ == '__main__':
    main()
