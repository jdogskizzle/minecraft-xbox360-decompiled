"""Writes translated statements (translate.py) as C++: names for variables, calls inside expressions where the order allows it, types.

A `Names` object says what things are called; a family of classes brings its own (write_blocks.py)."""
import collections, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from translate import (wide, Assign, Break, C, Call, Continue, Eval, Goto, If, Let, Loop, Return, Store, Unsupported, Var, add, boolean, children, is_c, negate,
                       rebuild, select, signed, walk, RELEASE)

KEYWORDS = {'short', 'default', 'this', 'new', 'delete', 'class', 'register', 'switch', 'case', 'union', 'signed', 'long', 'int', 'char', 'float', 'double', 'operator', 'and', 'or', 'not', 'log', 'log2', 'floor',
            'word', 'size', 'field', 'slot', 'addr', 'data', 'text', 'member', 'setMember', 'template', 'const', 'static', 'auto', 'bool', 'void', 'true', 'false', 'for', 'if', 'else', 'do', 'while', 'return', 'break', 'continue', 'goto', 'random', 'number', 'properties', 'property', 'index'}
WIDTH = {'u8': 'uint8_t', 'u16': 'uint16_t', 's16': 'int16_t', 'u32': 'uint32_t', 's32': 'uint32_t', 'f32': 'float', 'f64': 'double', 'u64': 'uint64_t'}
BYTES = {'u8': 1, 'u16': 2, 's16': 2, 'u32': 4, 's32': 4, 'f32': 4, 'f64': 8, 'u64': 8}


def two_draws(e):
    """the seeds of the two numbers Random::nextDouble puts together: (seed >> 22 << 27) + (next seed >> 21)"""
    if e[0] != 'sum64' or e[1][0] != 'shl64' or e[1][2] != ('c', 27) or e[1][1][0] not in ('s64', 'u64') or e[2][0] not in ('s64', 'u64'): return None
    high, low = e[1][1][1], e[2][1]
    return (high[1], low[1]) if high[0] == low[0] == 'shr64' and high[2] == ('c', 22) and low[2] == ('c', 21) else None


# ---- walking statements
def expressions(s):
    if isinstance(s, (Let, Assign)): return [s.value] if s.value is not None else []
    if isinstance(s, Eval): return list(s.call.args)
    if isinstance(s, Store): return [s.address, s.value]
    if isinstance(s, If): return [s.condition]
    if isinstance(s, Return): return [s.value] if s.value is not None else []
    return []


def bodies(s): return [s.then, s.other] if isinstance(s, If) else [s.body] if isinstance(s, Loop) else []


def deep(e):
    """an expression's parts, going into the arguments of the calls written inside it"""
    for x in walk(e):
        yield x
        if x[0] == 'call' and x[1].inline:
            for a in x[1].args: yield from deep(a)


def every(statements):
    for s in statements:
        yield s
        for b in bodies(s): yield from every(b)


def change(s, f):
    if isinstance(s, (Let, Assign)): s.value = f(s.value) if s.value is not None else None
    elif isinstance(s, Eval): s.call.args = [f(a) for a in s.call.args]
    elif isinstance(s, Store): s.address, s.value = f(s.address), f(s.value)
    elif isinstance(s, If): s.condition = f(s.condition)
    elif isinstance(s, Return): s.value = f(s.value) if s.value is not None else None


def replace_in(e, old, new):
    if e == old: return new
    if e[0] == 'call' and e[1].inline: e[1].args = [replace_in(a, old, new) for a in e[1].args]; return e
    return rebuild(e, lambda x: replace_in(x, old, new))


def simplify(e):
    e = rebuild(e, simplify)
    if e[0] == 'sel': return select(e[1], e[2], e[3])
    if e[0] == 'cmp' and is_c(e[4], 0) and e[2] != 'f' and e[1] in ('==', '!=') and boolean(e[3]) and e[3][0] != 'c': return e[3] if e[1] == '!=' else negate(e[3])
    if e[0] == 'not1' and e[1][0] in ('cmp', 'not1', 'and2', 'or2'): return negate(e[1]) if not (e[1][0] == 'cmp' and e[1][2] == 'f' and e[1][1] not in ('==', '!=')) else e
    if e[0] == 'u8' and boolean(e[1]): return e[1]
    return e


def still_called(e, calls):
    """the statements left of an expression whose value nobody needs: the calls that were written into it and stand nowhere else (`calls`: how often each does)"""
    if e is None: return []
    if e[0] == 'call':
        if not e[1].inline or calls[id(e[1])] > 1: return []
        e[1].inline = False
        Tidier.KEPT += 1
        return [Eval(e[1])]
    if e[0] in ('sel', 'and2', 'or2'):
        ways = [still_called(x, calls) for x in (e[2:4] if e[0] == 'sel' else (e[2], None) if e[0] == 'and2' else (None, e[2]))]
        if any(ways): return [If(e[1], *ways)] if ways[0] else [If(negate(e[1]), ways[1], [])]
        return still_called(e[1], calls)
    return [s for x in children(e) for s in still_called(x, calls)]


class Tidier:
    """Makes the statements read like written code without changing what they do or in which order."""
    limit = 16
    KEPT = 0
    def __init__(self, stable): self.stable = stable

    def run(self, statements):
        for _ in range(40):
            self.changed = False
            self.count(statements)
            self.pass_(statements)
            if not self.changed: return statements
        return statements

    def count(self, statements):
        self.uses, self.calls, self.sets = collections.Counter(), collections.Counter(), collections.Counter()
        for s in every(statements):
            if isinstance(s, Assign): self.sets[s.var] += 1
            for e in expressions(s):
                for x in deep(e):
                    if x[0] == 'var': self.uses[x[1]] += 1
                    if x[0] == 'call': self.calls[id(x[1])] += 1

    def plain(self, e): return all((x[0] != 'ld' or self.stable(x)) and x[0] != 'call' for x in deep(e))

    def weigh(self, call): return 3 + sum(self.heavy(a) for a in call.args)

    def place(self, e, wanted):
        """can `wanted`, which now happens just before, happen inside e instead? (once, always reached, and nothing else in e notices)"""
        if e == wanted: return True
        k = e[0]
        if k in ('sel', 'and2', 'or2'): return self.place(e[1], wanted)
        if k == 'call' and not e[1].inline: return False
        parts = e[1].args if k == 'call' else children(e)
        inside = [p for p in parts if any(x == wanted for x in deep(p))]
        if len(inside) != 1: return False
        if not all(self.plain(p) for p in parts if p is not inside[0]): return False
        if k == 'ld': return self.place(inside[0], wanted)
        return self.place(inside[0], wanted)

    def heavy(self, e):
        """how much there is to read in an expression: its calls count most"""
        return sum(3 if x[0] == 'call' and x[1].inline else 0 if x[0] in ('c', 'add') else 1 for x in deep(e))

    def fits(self, s, wanted, value, reads=False):
        if sum(self.heavy(e) for e in expressions(s)) + self.heavy(value) > self.limit: return False
        es = expressions(s)
        inside = [e for e in es if any(x == wanted for x in deep(e))]
        if len(inside) != 1: return False
        if isinstance(s, Store) or isinstance(s, Eval):
            if not all(self.plain(e) for e in es if e is not inside[0]): return False
        return sum(1 for x in deep(inside[0]) if x == wanted) == 1 and self.place(inside[0], wanted)

    def pass_(self, body):
        i = 0
        while i < len(body):
            s = body[i]
            for b in bodies(s): self.pass_(b)
            change(s, simplify)
            following = body[i + 1] if i + 1 < len(body) else None
            if isinstance(s, Let) and self.uses[s.var] == 0:
                # never read: the value is not needed
                if self.sets[s.var] == 0 or not self.uses[s.var]:
                    self.remove_sets(body, s.var); body[i:i + 1] = still_called(s.value, self.calls); self.changed = True; self.recount(); continue
            if isinstance(s, Assign) and self.uses[s.var] == 0: body[i:i + 1] = still_called(s.value, self.calls); self.changed = True; self.recount(); continue
            if isinstance(s, Assign) and s.value == ('var', s.var): body.pop(i); self.changed = True; continue
            if isinstance(s, If) and not s.then and not s.other:
                if not any(x[0] == 'call' for x in deep(s.condition)): body.pop(i); self.changed = True; continue
            # uint32_t inner = 0; ... inner = a; ...; outer = inner;   ->   outer = a
            if isinstance(s, Let) and s.value is None and self.uses[s.var] == 1:
                j = next((j for j in range(i + 1, min(i + 3, len(body))) if isinstance(body[j], Assign) and body[j].value == ('var', s.var)), None)
                if j is not None and not any(x == ('var', body[j].var) for t in every(body[i:j]) for e in expressions(t) for x in deep(e)) and s.var.floating == body[j].var.floating:
                    for t in every(body[i + 1:j]):
                        if isinstance(t, Assign) and t.var is s.var: t.var = body[j].var
                    body.pop(j); body.pop(i); self.changed = True; self.recount(); continue
            if isinstance(s, If) and not s.then: s.condition, s.then, s.other = negate(s.condition), s.other, []; self.changed = True
            if isinstance(s, Eval) and following is not None and self.calls[id(s.call)] == 1 and self.fits(following, ('call', s.call), ('c', 0)) and self.weigh(s.call) + sum(self.heavy(e) for e in expressions(following)) <= self.limit:
                s.call.inline = True; body.pop(i); self.changed = True; i = max(0, i - 2); continue
            if isinstance(s, Let) and s.value is not None and not self.sets[s.var]:
                simple = s.value[0] in ('arg', 'c', 'sp') or s.value[0] == 'call' and not s.value[1].inline or s.value[0] == 'var' and not self.sets[s.value[1]] or s.value[0] == 'ld' and self.stable(s.value)
                if simple and not (s.value[0] == 'arg' and s.value[1] in getattr(self, 'written', ())):
                    for t in body[i + 1:]: self.replace_all([t], ('var', s.var), s.value)
                    body.pop(i); self.changed = True; self.count_again = True; self.recount(); continue
                if following is not None and self.uses[s.var] == 1 and self.fits(following, ('var', s.var), s.value):
                    change(following, lambda e: replace_in(e, ('var', s.var), s.value)); body.pop(i); self.changed = True; self.recount(); i = max(0, i - 2); continue
            # var v; if (c) v = a; else v = b;   ->   v = c ? a : b
            if isinstance(s, Let) and s.value is None and isinstance(following, If) and self.sets[s.var] == 2 and len(following.then) == 1 == len(following.other) and \
                    all(isinstance(b[0], Assign) and b[0].var is s.var for b in (following.then, following.other)):
                a, b = following.then[0].value, following.other[0].value
                s.value = simplify(select(following.condition, a, b)); body.pop(i + 1); self.sets[s.var] = 0; self.changed = True; continue
            # if (c) return a; return b;   ->   return c ? a : b   (when that is a truth value)
            if isinstance(s, If) and not s.other and len(s.then) == 1 and isinstance(s.then[0], Return) and isinstance(following, Return) and s.then[0].value is not None and following.value is not None:
                a, b = s.then[0].value, following.value
                if boolean(a) and boolean(b) and (a[0] == 'c' or b[0] == 'c'):
                    if is_c(b, 0): value = s.condition if is_c(a, 1) else ('and2', s.condition, a)
                    elif is_c(b, 1): value = negate(s.condition) if is_c(a, 0) else ('or2', negate(s.condition), a)
                    elif is_c(a, 1): value = ('or2', s.condition, b)
                    else: value = ('and2', negate(s.condition), b)
                    following.value = value; body.pop(i); self.changed = True; continue
            # if (c) { ...; return r; } return r;   ->   if (c) { ... } return r;
            if isinstance(s, If) and not s.other and s.then and isinstance(s.then[-1], Return) and isinstance(following, Return) and s.then[-1].value == following.value and (following.value is None or self.plain(following.value)):
                s.then.pop(); self.changed = True; continue
            if isinstance(s, Loop) and s.body:
                last = s.body[-1]
                if isinstance(last, Continue): s.body.pop(); self.changed = True; continue
                # if (c) { ...; continue; } break;   ->   if (!c) break; ...
                if isinstance(last, Break) and len(s.body) > 1 and isinstance(s.body[-2], If) and not s.body[-2].other and s.body[-2].then and isinstance(s.body[-2].then[-1], Continue):
                    inner = s.body[-2]
                    s.body[-2:] = [If(negate(inner.condition), [Break()], [])] + inner.then[:-1]; self.changed = True; continue
            if isinstance(s, If) and len(s.then) == 1 and isinstance(s.then[0], If) and not s.other and not s.then[0].other:
                s.condition, s.then = ('and2', s.condition, s.then[0].condition), s.then[0].then; self.changed = True
            i += 1

    def recount(self): self.count(self.top)

    def remove_sets(self, body, var):
        for s in list(body):
            for b in bodies(s): self.remove_sets(b, var)
            if isinstance(s, Assign) and s.var is var:
                at = next(i for i, t in enumerate(body) if t is s)
                body[at:at + 1] = still_called(s.value, self.calls)

    def replace_all(self, statements, old, new):
        for s in statements:
            change(s, lambda e: replace_in(e, old, new))
            for b in bodies(s): self.replace_all(b, old, new)


PRECEDENCE = {'*': 5, '/': 5, '%': 5, '+': 6, '-': 6, '<<': 7, '>>': 7, '<': 9, '<=': 9, '>': 9, '>=': 9, '==': 10, '!=': 10, '&': 11, '^': 12, '|': 13, '&&': 14, '||': 15, '?': 16}


def as_float(text):
    import struct
    try: return struct.unpack('>f', struct.pack('>f', float(text)))[0]
    except OverflowError: return None


class Writer:
    def __init__(self, names): self.names = names

    def write(self, statements, parameters, result):
        """the text of a function's body; `parameters` maps argument registers to (type, name), `result` is the C++ type it returns"""
        if result == 'bool':
            for s in every(statements):
                if isinstance(s, Return) and s.value is not None: s.value = self.truth(s.value)
        self.names.idioms(statements)
        tidier = Tidier(self.names.stable); tidier.top = statements
        tidier.run(statements)
        self.parameters, self.result = parameters, result
        self.used, self.functions = {n for _, n in parameters.values()}, {}
        self.calls, self.uses, self.raw = tidier.calls, tidier.uses, collections.Counter()
        tidier.count(statements)
        self.calls, self.uses, self.sets = tidier.calls, tidier.uses, tidier.sets
        self.used |= {re.sub(r'\W', '', self.names.function(x.call if isinstance(x, Eval) else x[1], self)) for s in every(statements) for x in [s] + [y for e in expressions(s) for y in deep(e)]
                      if (isinstance(x, Eval) and x.call.kind == 'direct' and x.call.target != RELEASE and x.call.target not in self.names.known.accessors) or (isinstance(x, tuple) and x[0] == 'call' and x[1].kind == 'direct' and x[1].inline and x[1].target not in self.names.known.accessors)}
        self.all = [x for s in every(statements) for e in expressions(s) for x in deep(e)]
        self.regions = self.names.frame(self, statements)
        for s in every(statements): self.name(s)
        lines = [f'    {t}' for t in self.regions.declarations] + self.block(statements, 1)
        return lines

    def truth(self, e):
        """a value of which only the lowest byte counts, being true or false"""
        while e[0] == 'u8': e = e[1]
        if e[0] == 'c' and e[1] & 0xFF not in (0, 1): raise Unsupported(f'returns {e[1]}, but its signature says bool')
        if e[0] == 'c': return C(1 if e[1] & 0xFF else 0)
        if e[0] == 'call' and not e[1].numeric: e[1].boolean = True
        if e[0] == 'sel': return select(e[1], self.truth(e[2]), self.truth(e[3]))
        return e

    # ---- names
    def unique(self, name):
        name = re.sub(r'\W', '', name) or 'value'
        if name in KEYWORDS or name[0].isdigit(): name = {'random': 'randomSource', 'default': 'defaultValue', 'data': 'dataValue'}.get(name, name + 'Value')
        base, n = name, 2
        while name in self.used: name = f'{base}{n}'; n += 1
        self.used.add(name); return name

    def name(self, s):
        if isinstance(s, Let) and s.var.name is None: s.var.name = self.unique(self.guess(s.var, s.value))
        if isinstance(s, Eval) and s.call.name is None and self.calls[id(s.call)]: s.call.name = self.unique(self.names.result(s.call, self))

    def guess(self, var, value):
        if value is None: value = var.arms[0].value if hasattr(var, 'arms') else None
        while value is not None and value[0] in ('u8', 'u16', 's8', 's16', 'single'): value = value[1]
        if value is None: return 'value'
        if value[0] == 'ld': return self.names.field_name(value[2], value[1], self)
        if value[0] == 'call': return self.names.result(value[1], self)
        if value[0] == 'seeds': return 'seed'
        if value[0] == 'slot': return 'method'
        if boolean(value) and value[0] != 'c': return 'matches'
        if value[0] == 'arg' and value[1] in self.parameters: return self.parameters[value[1]][1] + 'Now'
        return 'count' if var.why == 'loop' and value[0] == 'c' else 'value'

    # ---- statements
    def kind(self, e):
        if e is None: return 'uint32_t'
        if self.floating(e): return 'double'
        if wide(e): return 'uint64_t'
        return 'bool' if boolean(e) and e[0] != 'c' else 'uint32_t'

    def floating(self, e):
        k = e[0]
        if k == 'arg': return e[1][0] == 'f'
        if k == 'call': return e[1].result == 'f1'
        if k == 'var': return e[1].floating
        if k == 'ld': return e[1] in ('f32', 'f64')
        if k == 'sel': return self.floating(e[2]) or self.floating(e[3])
        return k in ('fc', 'fop', 'i2d', 'single', 'fneg', 'fabs', 'fma', 'fsqrt', 'bitsf', 'bitsd')

    def block(self, statements, depth):
        pad, out = '    ' * depth, []
        for s in statements:
            if isinstance(s, Let):
                kind = 'double' if s.var.floating else 'uint64_t' if s.var.wide else 'uint32_t'
                if s.value is None: out.append(f'{pad}{kind} {s.var.name} = 0;')
                else: out.append(f'{pad}{"const " if not self.sets[s.var] else ""}{self.kind(s.value) if not self.sets[s.var] else kind} {s.var.name} = {self.text(s.value)};')
            elif isinstance(s, Assign):
                step = s.value[0] == 'add' and s.value[1] == ('var', s.var)
                if step and s.value[2] == C(1): out.append(f'{pad}{s.var.name}++;')
                elif step and s.value[2] == C(-1): out.append(f'{pad}{s.var.name}--;')
                elif step: out.append(f'{pad}{s.var.name} += {self.text(s.value[2])};')
                else: out.append(f'{pad}{s.var.name} = {self.text(s.value)};')
            elif isinstance(s, Eval):
                text = self.names.call(s.call, self)
                if s.call.name: out.append(f'{pad}const {self.names.returned(s.call)} {s.call.name} = {text};')
                else: out.append(f'{pad}{text};')
            elif isinstance(s, Store): out.append(f'{pad}{self.names.store(s, self)};')
            elif isinstance(s, Return):
                if s.value is None: out.append(f'{pad}return;')
                else: out.append(f'{pad}return {self.result_text(s.value)};')
            elif isinstance(s, Break): out.append(f'{pad}break;')
            elif isinstance(s, Goto):
                which = 'next' if s.next else 'label'
                if s.loop.get(which) is True: s.loop[which] = self.unique('next' if s.next else 'done')
                out.append(f'{pad}goto {s.loop[which]};')
            elif isinstance(s, Continue): out.append(f'{pad}continue;')
            elif isinstance(s, Loop):
                first, condition, body = s.body[0] if s.body else None, 'true', s.body
                if isinstance(first, If) and not first.other and len(first.then) == 1 and isinstance(first.then[0], Break): condition, body = self.test(negate(first.condition)), s.body[1:]
                inside = self.block(body, depth + 1)
                if isinstance(s.loop.get('next'), str): inside = [f'{pad}    {{'] + ['    ' + l for l in inside] + [f'{pad}    }}', f'{pad}    {s.loop["next"]}:;']
                out += [f'{pad}while ({condition}) {{'] + inside + [f'{pad}}}']
                if isinstance(s.loop.get('label'), str): out.append(f'{pad}{s.loop["label"]}:;')
            elif isinstance(s, If):
                special = self.names.conditional(s, self)
                if special: out.append(pad + special + ';'); continue
                then, condition = self.block(s.then, depth + 1), self.test(s.condition)
                def simple(b, lines): return len(b) == 1 and len(lines) == 1 and not isinstance(b[0], (If, Loop, Let))
                if simple(s.then, then) and not s.other and len(condition) + len(then[0]) < 150: out.append(f'{pad}if ({condition}) {then[0].strip()}'); continue
                out += [f'{pad}if ({condition}) {{'] + then
                other = s.other
                if len(other) == 1 and isinstance(other[0], If):
                    rest = self.block(other, depth)
                    if rest[0].startswith(pad + 'if ('): out += [f'{pad}}} else {rest[0].strip()}'] + rest[1:]; continue
                if other: out += [f'{pad}}} else {{'] + self.block(other, depth + 1)
                out.append(f'{pad}}}')
        return out

    def result_text(self, e):
        if self.result == 'bool':
            while e[0] in ('u8',): e = e[1]
            if e[0] == 'c': return 'true' if e[1] & 0xFF else 'false'
            if not boolean(e): return f'uint8_t({self.text(e)}) != 0' if e[0] != 'arg' or self.parameters[e[1]][0] != 'bool' else self.text(e)
            return self.test(e)
        return self.text(e)

    # ---- expressions
    def test(self, e, outer=20):
        """an expression where only its being zero or not counts"""
        text, level = self.expression(e, True)
        return f'({text})' if level > outer else text

    def signed_in_cpp(self, e):
        """C++ works with bytes and half words as plain int, so what is written for this may be less than 0 where the game has a large number"""
        k = e[0]
        if k == 'neg': return self.small(e[1])
        if k == 'add': return self.small(e[1]) and (e[2][0] == 'c' and signed(e[2][1]) < 0 or self.signed_in_cpp(e[1]) or self.signed_in_cpp(e[2])) and self.small(e[2])
        if k == 'sub': return self.small(e[1]) and self.small(e[2])
        if k in ('mul', 'shl', 'and', 'or', 'xor'): return self.small(e[1]) and self.small(e[2]) and (self.signed_in_cpp(e[1]) or self.signed_in_cpp(e[2]))
        if k == 'not': return self.small(e[1])
        if k == 'sel': return self.small(e[2]) and self.small(e[3]) and (self.signed_in_cpp(e[2]) or self.signed_in_cpp(e[3]))
        return False

    def small(self, e):
        """is this an int in C++?"""
        k = e[0]
        if k == 'c': return e[1] < 0x80000000 or signed(e[1]) >= -0x8000
        if k == 'ld': return e[1] in ('u8', 'u16')
        if k in ('u8', 'u16'): return True
        if k in ('neg', 'not'): return self.small(e[1])
        if k in ('add', 'sub', 'mul', 'shl', 'shr', 'and', 'or', 'xor'): return self.small(e[1]) and self.small(e[2])
        return k == 'sel' and self.small(e[2]) and self.small(e[3])

    def unsigned(self, e, outer=20):
        return f'uint32_t({self.text(e)})' if self.signed_in_cpp(e) else self.text(e, outer)

    def text(self, e, outer=20):
        text, level = self.expression(e)
        return f'({text})' if level > outer else text

    def number(self, n):
        """a constant"""
        if 0x82000000 <= n < 0x82E00000: return f'0x{n:08X}'
        if n >= 0xFFFF8000: return str(signed(n))
        if n >= 0x10000: return f'0x{n:X}'
        return str(n)

    def expression(self, e, short=False):
        """(text, precedence); `short`: only being zero or not counts"""
        k = e[0]
        binary = lambda a, op, b: (f'{self.text(a, PRECEDENCE[op])} {op} {self.text(b, PRECEDENCE[op] - 1)}', PRECEDENCE[op])
        integer = lambda x: str(signed(x[1])) if x[0] == 'c' else f'int32_t({self.text(x)})'
        if k == 'c': return self.number(e[1]), 0
        if k == 'arg': return self.names.argument(e, self), 0
        if k == 'var': return e[1].name, 0
        if k == 'call':
            c = e[1]
            return (self.names.call(c, self) if c.inline else c.name), 0
        if k == 'sp': return self.regions.address(e[1], self), 0
        if k == 'fc':
            v = e[1]
            if e[2] == 'f32':
                short = next((f'{v:.{n}g}' for n in range(1, 10) if as_float(f'{v:.{n}g}') == v), repr(v))
                if v != v or v in (float('inf'), float('-inf')): return ('std::numeric_limits<float>::quiet_NaN()' if v != v else ('-' if v < 0 else '') + 'std::numeric_limits<float>::infinity()'), 0
                t = short if any(c in short for c in '.en') else short + '.0'
                return (t + 'f' if float(t) != v else t), 0
            return repr(v), 0
        if k == 'ld': return self.names.load(e, self), 0
        if k == 'posed': return f'pose.unknown_0x{e[2]:X}', 0
        if k == 'pose': return ('pose' if e[1] == ('c', 0) else f'AnimationParameters::at({self.text(e[1])})'), 0
        if k == 'add':
            a, b = e[1], e[2]
            if b[0] == 'c' and 0x82000000 <= b[1] < 0x83000000: return f'0x{b[1]:08X} + {self.text(a, 5)}', 6          # a table in the game's data
            if b[0] == 'c' and signed(b[1]) < 0: return f'{self.text(a, 6)} - {-signed(b[1])}', 6
            return f'{self.text(a, 6)} + {self.text(b, 5)}', 6
        if k == 'sub': return binary(e[1], '-', e[2])
        if k == 'neg': return f'0 - {self.text(e[1], 5)}', 6
        if k == 'not': return f'~{self.text(e[1], 3)}', 3
        if k == 'mul': return binary(e[1], '*', e[2])
        if k == 'sdiv': return f'uint32_t({integer(e[1])} / {integer(e[2])})', 0
        if k == 'udiv': return f'{self.unsigned(e[1], 5)} / {self.unsigned(e[2], 4)}', 5
        if k == 'mulhigh': return f'uint32_t(int64_t({integer(e[1])}) * {integer(e[2])} >> 32)', 0
        if k == 'and': return binary(e[1], '&', e[2])
        if k == 'or': return binary(e[1], '|', e[2])
        if k == 'xor': return binary(e[1], '^', e[2])
        if k in ('shl', 'shr') and e[2][0] == 'c': return f'{(self.text if k == "shl" else self.unsigned)(e[1], 5)} {"<<" if k == "shl" else ">>"} {e[2][1]}', 7
        if k == 'sar' and e[2][0] == 'c': return f'uint32_t({integer(e[1])} >> {e[2][1]})', 0
        if k in ('shl', 'shr', 'sar'): return f'shift::{ {"shl": "left", "shr": "right", "sar": "rightSigned"}[k] }({self.text(e[1])}, {self.text(e[2])})', 0
        if k == 'rotl':
            x, n = e[1], e[2][1]
            most = x[2][1] if x[0] == 'and' and x[2][0] == 'c' else {'u8': 0xFF, 'u16': 0xFFFF}.get(x[1] if x[0] == 'ld' else x[0], 0xFFFFFFFF)
            if most << n < 1 << 32: return f'{self.text(x, 5)} << {n}', 7          # nothing comes round
            return f'std::rotl(uint32_t({self.text(x)}), {n})', 0
        if k == 'clz': return f'uint32_t(std::countl_zero(uint32_t({self.text(e[1])})))', 0
        if k in ('u8', 'u16'):
            if e[1][0] == 'arg' and self.parameters.get(e[1][1], ('',))[0] == 'bool': return self.text(e[1]), 0
            return f'{WIDTH[k]}({self.text(e[1])})', 0
        if k in ('s8', 's16'): return f'uint32_t(int{k[1:]}_t({self.text(e[1])}))', 0
        if k in ('s64', 'u64'): return (f'int64_t({integer(e[1])})' if k == 's64' else f'uint64_t({self.unsigned(e[1])})'), 0
        if k == 'seeds': return f'nextSeed({self.text(e[1])})', 0
        if k == 'slot': return self.names.slot(e[1], e[2]), 0
        if k == 'c64':
            n = signed(e[1], 64)
            return (str(n) if abs(n) < 1 << 31 else f'0x{e[1]:X}'), 0
        if k == 'op64': return self.long(e)
        if k == 'd2l': return f'truncatedLong({self.text(e[1])})', 0
        if k == 'bits64': return f'std::bit_cast<uint64_t>(double({self.text(e[1])}))', 0
        if k == 'bitsd': return f'std::bit_cast<double>(uint64_t({self.text(e[1])}))', 0
        if k == 'bitsf': return f'double(std::bit_cast<float>(uint32_t({self.text(e[1])})))', 0
        if k == 'bitsi': return f'std::bit_cast<uint32_t>(float({self.text(e[1])}))', 0
        if k == 'mulhighu': return f'uint32_t(uint64_t({self.unsigned(e[1])}) * {self.unsigned(e[2], 4)} >> 32)', 0
        if k == 'sub64': return f'{self.text(e[1], 6)} - {self.text(e[2], 5)}', 6
        if k == 'low32' and e[1][0] in ('var', 'sel') and not wide(e[1]): return self.expression(e[1], short)
        if k == 'low32': return f'uint32_t({self.text(e[1])})', 0
        draws = two_draws(e)
        if draws: return f'twoDraws({self.text(draws[0])}, {self.text(draws[1])})', 0
        if k == 'sum64': return f'({self.text(e[1])}) + {self.text(e[2], 5)}', 6
        if k == 'shl64': return f'{self.text(e[1], 5)} << {e[2][1]}', 7
        if k == 'shr64': return f'uint32_t({self.text(e[1], 5)} >> {e[2][1]})', 0
        if k == 'pair': return f'pairOf({self.text(e[1])}, {self.text(e[2])})', 0
        if k == 'cmp':
            _, op, kind, a, b = e
            a, b = [('low32', x) if x[0] in ('var', 'call') and getattr(x[1], 'widened', False) and not getattr(x[1], 'compared_whole', False) else x for x in (a, b)]
            if not short and op == '!=' and is_c(b, 0) and kind != 'f': return f'{self.text(a, 9)} != 0' if not (a[0] == 'arg' and self.parameters.get(a[1], ('',))[0].endswith('*')) else f'{self.parameters[a[1]][1]} != nullptr', 10
            if is_c(b, 0) and op in ('==', '!=') and a[0] == 'arg' and self.parameters.get(a[1], ('',))[0].endswith('*'): return ('' if op == '!=' else '!') + self.parameters[a[1]][1], 3 if op == '==' else 0
            if is_c(b, 0) and op in ('==', '!=') and kind != 'f' and (a[0] in ('call', 'ld', 'arg', 'var', 'u8', 'sp')): return (('' if op == '!=' else '!') + self.text(a, 3)), 3 if op == '==' else 0
            if kind == 's' and b[0] == 'c' and 0x82000000 <= b[1] < 0x83000000: kind = 'u'          # an address in the game's image
            if kind == 's' and (wide(a) or wide(b)) and op not in ('==', '!='):
                left, right = [f'int64_t({self.text(x)})' if wide(x) else self.text(x) if x[0] in ('s64', 'u64') else integer(x) for x in (a, b)]
                return f'{left} {op} {right}', PRECEDENCE[op]
            if b[0] == 'c' and b[1] and a[0] == 'call' and a[1].kind == 'get' and a[1].boolean:          # the byte itself is compared
                a[1].boolean = False
            if kind == 's' and op not in ('==', '!='): return f'{integer(a)} {op} {integer(b)}', PRECEDENCE[op]
            if kind != 'f' and op not in ('==', '!='): return f'{self.unsigned(a, PRECEDENCE[op])} {op} ' + (f'{b[1]}u' if b[0] == 'c' and b[1] >= 0xFFFF8000 else self.unsigned(b, PRECEDENCE[op] - 1)), PRECEDENCE[op]
            right = f'{b[1]}u' if b[0] == 'c' and kind != 'f' and b[1] >= 0xFFFF8000 else self.text(b, PRECEDENCE[op] - 1)
            return f'{self.text(a, PRECEDENCE[op])} {op} {right}', PRECEDENCE[op]
        if k == 'not1': return f'!{self.test(e[1], 3)}', 3
        if k == 'and2': return f'{self.test(e[1], 14)} && {self.test(e[2], 14)}', 14
        if k == 'or2': return f'{self.mixed(e[1])} || {self.mixed(e[2])}', 15
        if k == 'sel':
            a, b = self.text(e[2], 15), self.text(e[3], 16)
            return f'{self.test(e[1], 15)} ? {a} : {b}', 16
        if k == 'fop' and e[1] in '+-' and any(x[0] == 'fop' and x[1] == '*' for x in e[2:4]):
            return binary(*[f if isinstance(f, str) else ('product', f) if f[0] == 'fop' and f[1] == '*' else f for f in (e[2], e[1], e[3])])
        if k == 'product': return f'product({self.text(e[1][2])}, {self.text(e[1][3])})', 0
        if k == 'fop':
            if self.short(e[2]) and self.short(e[3]): return f'double({self.text(e[2])}) {e[1]} {self.text(e[3], PRECEDENCE[e[1]] - 1)}', PRECEDENCE[e[1]]         # the processor works with doubles
            return binary(e[2], e[1], e[3])
        if k == 'single':
            x = e[1]
            if x[0] == 'fop' and x[1] in '+-' and self.short(x[2]) and self.short(x[3]) and (self.rounded_product(x[2]) or self.rounded_product(x[3])):          # as floats the compiler would make one step of it
                a, b = [f'double({self.text(e)})' if self.rounded_product(e) else self.text(e, PRECEDENCE[x[1]] - i) for i, e in enumerate(x[2:4])]
                return f'float({a} {x[1]} {b})', 0
            if x[0] == 'fop' and self.short(x[2]) and self.short(x[3]): return f'float({self.text(x[2], PRECEDENCE[x[1]])} {x[1]} {self.text(x[3], PRECEDENCE[x[1]] - 1)})', 0         # one step on two floats gives the same either way
            return f'float({self.text(x)})', 0
        if k == 'i2d' and e[1] == 'wide' and two_draws(e[2]): return f'double({self.text(e[2])})', 0
        if k == 'i2d' and e[1] == 'wide': return f'double(int64_t({self.text(e[2])}))', 0
        if k == 'i2d': return f'double({integer(e[2]) if e[1] == "s64" else "uint32_t(" + self.text(e[2]) + ")"})', 0
        if k == 'd2i': return f'uint32_t(truncated({self.text(e[1])}))', 0
        if k == 'fneg': return f'-{self.text(e[1], 3)}', 3
        if k == 'fabs': return f'std::fabs({self.text(e[1])})', 0
        if k == 'fsqrt': return f'std::sqrt({"double(" + self.text(e[1]) + ")" if self.short(e[1]) else self.text(e[1])})', 0
        if k == 'fma':
            op, a, b, c = e[1:]
            first = f'double({self.text(a)})' if self.short(a) and self.short(b) else self.text(a, 5)
            t = f'{first} * {self.text(b, 4)} {"-" if "sub" in op else "+"} {self.text(c, 5)}'       # one step for the processor, and for the compiler
            return (f'-({t})', 3) if op.startswith('fn') else (t, 6)
        raise Unsupported(f'cannot write {k}')

    def rounded_product(self, e):
        """a product of two floats that is rounded before anything is added to it"""
        if e[0] == 'fneg': return self.rounded_product(e[1])
        return e[0] == 'single' and e[1][0] == 'fop' and e[1][1] == '*' and self.short(e[1][2]) and self.short(e[1][3])

    def short(self, e):
        """is what is written for a floating point number a float in C++? Two of those would be worked with as floats, which rounds once more"""
        k = e[0]
        if k == 'single' or k in ('ld', 'posed') and e[1] == 'f32': return True
        if k == 'fc': return e[2] == 'f32' and self.text(e).endswith(('f', ')', 'infinity()'))
        if k in ('fneg', 'fabs'): return self.short(e[1])
        if k == 'sel': return self.short(e[2]) and self.short(e[3])
        return False

    def long(self, e):
        """arithmetic on numbers of 64 bits; a shorter operand is made as long first"""
        op, x, y = e[1:]
        def operand(v, level, sign=False):
            if v[0] == 'c': v = ('c64', signed(v[1]) & (1 << 64) - 1)
            if v[0] == 'c64': return self.text(v, level)
            if sign: return f'int64_t({self.text(v[1] if v[0] == "s64" else v)})' if v[0] != 's64' else self.text(v)
            if wide(v) or v[0] in ('s64', 'u64'): return self.text(v, level)
            if v[0] in ('s8', 's16', 'sar') or v[0] == 'ld' and v[1] in ('s16', 's32'): return f'int64_t(int32_t({self.text(v)}))'          # the machine extends these with their sign, over all 64 bits
            return f'uint64_t({self.unsigned(v)})'
        if op == '~': return f'~{operand(x, 3)}', 3
        if op == 'mulhigh': return f'highProduct({operand(x, 20)}, {operand(y, 20)})', 0
        if op == '/u': return f'{operand(x, 5)} / {operand(y, 4)}', 5
        if op in '/%': return f'uint64_t({operand(x, 5, True)} {op} {operand(y, 4, y[0] not in ("c", "c64"))})', 0
        if op in ('>>', '>>u'):
            by = str(y[1]) if y[0] == 'c' else f'({self.text(y)} & 63)'
            return (f'uint64_t({operand(x, 7, True)} >> {by})', 0) if op == '>>' else (f'{operand(x, 7)} >> {by}', 7)
        if op == '<<': return (f'uint64_t({operand(x, 20)})' if x[0] in ('c', 'c64') else operand(x, 7)) + ' << ' + (str(y[1]) if y[0] == 'c' else f'({self.text(y)} & 63)'), 7
        level = PRECEDENCE[op]
        return f'{operand(x, level)} {op} {operand(y, level - 1)}', level

    def mixed(self, e):
        text, level = self.expression(e, True)
        return f'({text})' if level == 14 or level > 15 else text
