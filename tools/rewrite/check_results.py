#!/usr/bin/env python3
"""Rewritten methods declared void whose machine code gives something back.

The harness cannot see this fault: it does not compare what a void method leaves in r3, because most leave something there by
accident. (Grass and leaves lost their colour this way.) So this looks at the machine code: a method is named when a result is
left at every way out of it and either most methods at the same virtual slot return something, or a method that returns something
ends by calling it. Many of those named are harmless; read them."""
import collections, glob, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..', 'analysis')]
from machine import Machine, save_helper
import write_blocks
m = Machine(); k = write_blocks.Known(m)
KEPT=re.compile(r'r(1[4-9]|2\d|3[01])$')
def exits(L):
    """forward walk: the last thing that put something in r3, at every exit; and whether it was looked at afterwards"""
    where={int(l[2:],16):k for k,l in enumerate(L) if l.startswith('L ')}
    out=set(); todo=[(0,('self',),frozenset({'r3'}))]; seen=set()
    while todo:
        k,v,selfs=todo.pop()
        while k<len(L):
            if (k,v,selfs) in seen: break
            seen.add((k,v,selfs))
            l=L[k]; op,_,rest=l.partition(' '); args=rest.split(',')
            if op=='L': k+=1; continue
            if op in('bl','bctrl'):
                if op=='bl' and save_helper(int(args[-1],16)): k+=1; continue
                v=('call',args[-1] if op=='bl' else 'virtual'); selfs=frozenset(x for x in selfs if KEPT.match(x)); k+=1; continue
            if op=='bctr': out.add(('tail',)); break
            if op=='blr': out.add(v); break
            if op.startswith('b'):
                t=int(args[-1],16) if args[-1].startswith('0x') else None
                if op=='b':
                    if t in where: k=where[t]; continue
                    out.add(v if save_helper(t) or 0x82b8e600<=t<0x82b8e700 else ('tail',)); break
                if op.endswith('lr') or 'lr' in op: out.add(v)
                if t in where: todo.append((where[t],v,selfs))
                elif t: out.add(('tail',))
                k+=1; continue
            if op.startswith(('st','cmp','mt','dcb','fcmp','atomicadd')):
                if v[0]in('set','call') and op.startswith('cmp') and re.search(r'\br3\b',rest): v=('compared',)+v[1:]
                elif v[0] in('set','compared','call') and re.search(r'\br3\b',rest): v=('used' if re.search(r'\(r3\)',rest) else 'kept',)+v[1:]
                k+=1; continue
            d=args[0]
            if v[0] in('set','compared','kept') and d!='r3' and any(re.search(r'\br3\b',x) for x in args[1:]): v=('used',)+v[1:]
            if d=='r3':
                v=('self',) if op=='mr' and args[1] in selfs else ('set',l)
                selfs=selfs-{'r3'} if v[0]=='set' else selfs|{'r3'}
            elif op=='mr' and args[1] in selfs: selfs=selfs|{d}
            else: selfs=selfs-{d}
            k+=1
    return out

decl={}
for f in glob.glob('work/recomp/gen/game/glue/*.cpp'):
    for g in re.finditer(r'constexpr Function<0x([0-9A-F]{8}), ([^(]+)\(([^;]*)\)> (\w+)\{\};\nMCX_OVERRIDE',open(f).read()): decl[int(g[1],16)]=(g[4],g[2])
at=collections.defaultdict(set)
for c,v in k.vtable.items():
    for s in range(k.count[c]): at[k.word(v+4*s)].add((c,s))
def siblings(a):
    out=set()
    for c,s in at[a]:
        for b in set(k.bases[c])|{c}:
            fam=[d for d in k.vtable if b==d or b in k.bases[d]]
            if b in k.vtable and s>=k.count[b]: continue
            if b not in k.vtable and len(fam)>200: continue
            out|={k.word(k.vtable[d]+4*s) for d in fam if s<k.count[d]}
    return out-{a}
INT=lambda r: r not in('void','double','float')
sys.setrecursionlimit(9000)
memo={}
def value(a,depth=0):
    """how sure it is that a function gives something back in r3: 2 every way out leaves a value made for it, 1 perhaps, 0 no"""
    if a in memo: return memo[a]
    memo[a]=1
    L=m.lines.get(a)
    if not L: return 1
    worst=2
    for x in exits(L): worst=min(worst,way(x,L,depth))
    memo[a]=worst
    return worst
def way(x,L,depth=0):
    if x[0]=='self': return 0
    if x[0]=='tail':
        t=[l for l in L if l.startswith('b 0x')]
        w=[int(l.split()[-1],16) for l in t]; w=[q for q in w if q in m.lines and not save_helper(q)]
        return min([value(q,depth+1) for q in w] or [1])
    if x[0]=='call':
        if x[1].startswith('0x'):
            q=int(x[1],16); return value(q,depth+1) if q in m.lines else 1
        return 1
    if x[0]=='set': return 2
    return 1 if x[0]=='kept' else 0      # looked at and then left there

up = collections.defaultdict(list)
for a, (n, r) in decl.items():
    if not INT(r): continue
    L = m.lines.get(a) or []
    for x in exits(L):
        last = [int(x[1], 16)] if x[0] == 'call' and x[1].startswith('0x') else [int(l.split()[-1], 16) for l in L if l.startswith('b 0x')] if x[0] == 'tail' else []
        for q in last: up[q].append(n)
for a, (n, r) in sorted(decl.items(), key=lambda x: x[1][0]):
    if r != 'void': continue
    v = value(a)
    sisters = [decl[x] for x in siblings(a) if x in decl]; some = [x for x in sisters if INT(x[1])]
    if v == 2 and up[a] or v and some and 2 * len(some) >= len(sisters):
        print(n, '%08X' % a, f'{len(some)} of {len(sisters)} sisters return something', 'result handed on by ' + up[a][0] if up[a] else '')
