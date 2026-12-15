#!/usr/bin/env python3
"""Build the progress page from the local decompiled output (counts only) and the git history
of the symbol files. Writes work/site/index.html, a single self-contained page: no game code,
just counts, commit subjects and our own prose.

    build.py"""
import collections, datetime, html, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'analysis'))
sys.path.insert(0, os.path.join(HERE, '..', 'java'))
from decomp import ROOT, WORK, functions, family, library
from match import Hierarchy

AUTO = re.compile(r'(^|::)(vfunc_(off[0-9a-f]+_)?\d+|Function_[0-9A-Fa-f]+(_\d+)?|FUN_[0-9a-f]+|thunk_\w+)$')
SYSTEMS = [('Entity', 'Entities and mobs'), ('Block', 'Blocks'), ('Item', 'Items'), ('BlockEntity', 'Block entities')]


def generated():
    """addresses named by tools/naming/generated.py: startup, shutdown and factory code"""
    out = set()
    for line in open(os.path.join(ROOT, 'symbols', 'tu75.tsv')):
        p = line.rstrip('\n').split('\t')
        if len(p) >= 5 and 'generated.py' in p[4]:
            out.add(p[0].lower())
    return out


def coverage():
    """[(label, named, total)] for the game's own functions, and the library function count."""
    h = Hierarchy()
    members = {}
    for root, label in SYSTEMS:
        for c in family(root):
            if root in h.chain(c):
                members[c] = label
    counts = collections.defaultdict(lambda: [0, 0])
    libraries = 0
    for name, address, _ in functions():
        if library(address):
            libraries += 1
            continue
        if '::' in name and not name.startswith('std::'):
            label = members.get(name.rsplit('::', 1)[0], 'Other classes')
        else:
            label = 'Not yet tied to a class'
        counts[label][1] += 1
        counts[label][0] += not AUTO.search(name)
    order = [label for _, label in SYSTEMS] + ['Other classes', 'Not yet tied to a class']
    return [(label, *counts[label]) for label in order], libraries


def git(*args):
    return subprocess.run(['git', '-C', ROOT, *args], capture_output=True, text=True, check=True).stdout


def history():
    """[(date time, names in the database, commit subject)] for commits that changed them."""
    out = []
    files = ['symbols/tu75.tsv', 'symbols/tu75_vslots.tsv']
    for line in git('log', '--reverse', '--format=%H%x09%cI%x09%s', '--', *files).splitlines():
        commit, when, subject = line.split('\t', 2)
        names = 0
        for path in files:
            try:
                text = git('show', f'{commit}:{path}')
            except subprocess.CalledProcessError:
                continue
            for row in text.splitlines():
                p = row.split('\t')
                if row.startswith('#') or len(p) < 3 or p[0] in ('address', 'class'):
                    continue
                names += path.endswith('vslots.tsv') or p[1] == 'func'
        out.append((when, names, subject))
    return out


def recent(n=8):
    return [line.split('\t', 1) for line in git('log', f'-{n}', '--format=%cs%x09%s').splitlines()]


def bar(label, named, total, widest):
    share = named / total if total else 0
    return (f'<li><div class="row"><span>{html.escape(label)}</span>'
            f'<span class="num"><b>{share:.0%}</b> · {named:,} of {total:,}</span></div>'
            f'<div class="track" style="width:{max(total / widest * 100, 4):.1f}%" role="img" '
            f'aria-label="{html.escape(label)}: {named:,} of {total:,} functions named">'
            f'<div class="fill" style="width:{share * 100:.1f}%"></div></div></li>')


def main():
    glue = generated()
    systems, libraries = coverage()
    named = sum(n for _, n, _ in systems)
    in_page = sum(1 for _, address, _ in functions() if address.lower() in glue and not library(address))
    total = sum(t for _, _, t in systems)
    past = history()
    widest = max(t for _, _, t in systems)
    built = datetime.date.today().isoformat()
    page = TEMPLATE
    values = {
        'PERCENT': f'{named / total:.0%}', 'PERCENTNUMBER': f'{named / total * 100:.0f}', 'PERCENTRAW': f'{named / total * 100:.2f}',
        'GLUE': f'{in_page:,}', 'LOGIC': f'{(named - in_page) / total:.1%}', 'NAMED': f'{named:,}', 'TOTAL': f'{total:,}', 'LEFT': f'{total - named:,}', 'LIBRARY': f'{libraries:,}',
        'BARS': '\n'.join(bar(label, n, t, widest) for label, n, t in systems),
        'HISTORY': json.dumps([[w, n, s] for w, n, s in past]).replace('<', '\\u003c'),
        'ROWS': '\n'.join(f'<tr><td>{w[:10]}</td><td class="num">{n:,}</td><td>{html.escape(s)}</td></tr>'
                          for w, n, s in past[-12:]),
        'RECENT': '\n'.join(f'<li><time>{d}</time><span>{html.escape(s)}</span></li>' for d, s in recent()),
        'BUILT': built,
    }
    for key, value in values.items():
        page = page.replace('{{' + key + '}}', value)
    out = os.path.join(WORK, 'site')
    os.makedirs(out, exist_ok=True)
    open(os.path.join(out, 'index.html'), 'w').write(page)
    print(f'{named:,} of {total:,} game functions named ({named / total:.1%}); {len(past)} history points '
          f'-> {os.path.join(out, "index.html")}')


TEMPLATE = '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Xbox 360 Edition decomp progress</title>
<meta name="claude:search" content="Progress page for an unofficial decompilation of Minecraft: Xbox 360 Edition. Shows the share of game functions that have names, a breakdown by system, how the name database has grown, and recent changes.">
<link rel="preconnect" href="https://fonts.gstatic.com">
<link href="https://fonts.googleapis.com/css2?family=Silkscreen:wght@400;700&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>
/* one column: headline share, systems, growth, what works, recent changes */
:root {
  --bg: #f3f5f2; --panel: #ffffff; --ink: #1c2420; --muted: #5b665f; --line: #d8ded7;
  --named: #2f7d4a; --rest: #dde3dc;
  --display: 'Silkscreen', ui-monospace, monospace; --body: 'IBM Plex Sans', system-ui, sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) { color-scheme: dark; --bg: #121613; --panel: #1a201c; --ink: #e6ece7; --muted: #9aa79e; --line: #2c352f; --named: #5cc07c; --rest: #2c352f; }
}
:root[data-theme="dark"] { color-scheme: dark; --bg: #121613; --panel: #1a201c; --ink: #e6ece7; --muted: #9aa79e; --line: #2c352f; --named: #5cc07c; --rest: #2c352f; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 16px/1.55 var(--body); }
main { max-width: 760px; margin: 0 auto; padding: 32px 18px 56px; display: flex; flex-direction: column; gap: 36px; }
h1 { font: 700 1.5rem/1.3 var(--display); margin: 0 0 6px; text-wrap: balance; }
h2 { font-size: 1.05rem; margin: 0 0 12px; }
p { margin: 0; max-width: 65ch; }
.muted, .note { color: var(--muted); }
.note { font-size: .85rem; margin-top: 10px; }
.num { font-variant-numeric: tabular-nums; }
.hero { font: 700 clamp(3rem, 14vw, 5.5rem)/1 var(--display); color: var(--named); margin: 18px 0 8px; }
.unit { font: 600 .55em var(--body); margin-left: .08em; }
.meter { height: 22px; background: var(--rest); margin: 10px 0; }
.meter div { height: 100%; background: var(--named); }
ul { list-style: none; margin: 0; padding: 0; }
.systems { display: flex; flex-direction: column; gap: 14px; }
.row { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 4px; }
.track { height: 12px; background: var(--rest); }
.fill { height: 100%; background: var(--named); border-radius: 0 3px 3px 0; }
.panel { background: var(--panel); border: 1px solid var(--line); padding: 16px; }
#chart { position: relative; }
#chart svg { display: block; width: 100%; height: 200px; }
#tip { position: absolute; pointer-events: none; background: var(--ink); color: var(--bg); font-size: .8rem; padding: 6px 8px; max-width: 240px; display: none; }
details { margin-top: 10px; font-size: .9rem; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
td, th { border-bottom: 1px solid var(--line); padding: 4px 10px 4px 0; text-align: left; vertical-align: top; }
.log li { display: flex; gap: 14px; padding: 7px 0; border-bottom: 1px solid var(--line); }
time { color: var(--muted); white-space: nowrap; font-variant-numeric: tabular-nums; }
summary:focus-visible, svg:focus-visible { outline: 2px solid var(--named); }
</style>
</head>
<body>
<main>
<header>
  <h1>Xbox 360 Edition decomp</h1>
  <p class="muted">Working out what every function in Minecraft: Xbox 360 Edition (title update 75) does, so it can be read, changed and brought forward to newer Java Edition features.</p>
  <div class="hero">{{PERCENTNUMBER}}<span class="unit">%</span></div>
  <p><b class="num">{{NAMED}}</b> of <span class="num">{{TOTAL}}</span> game functions have a name. <span class="num">{{LEFT}}</span> to go.</p>
  <div class="meter" role="img" aria-label="{{PERCENT}} of game functions named"><div style="width:{{PERCENTRAW}}%"></div></div>
  <p class="note"><b class="num">{{GLUE}}</b> of the named functions are compiler-generated startup, shutdown and factory code, identified by exact pattern. Without them, <b class="num">{{LOGIC}}</b> of game functions are named.</p>
  <p class="note">A further {{LIBRARY}} functions belong to third-party and platform libraries and are not being named. A name can come from hand analysis, from matching Java Edition, or from a language model reading the code, and not every one is verified. Constructors and destructors named automatically are included.</p>
</header>

<section>
  <h2>By system</h2>
  <ul class="systems">
{{BARS}}
  </ul>
  <p class="note">Bar length is the number of functions; the filled part is named.</p>
</section>

<section>
  <h2>Names in the database</h2>
  <div class="panel"><div id="chart"><svg id="plot" tabindex="0" aria-label="Names in the database over time; the table below lists the values"></svg><div id="tip"></div></div></div>
  <p class="note">One entry can name a method in many classes at once, so this is smaller than the function count. A drop means names that turned out to be unreliable were removed.</p>
  <details><summary>Show as a table</summary><div class="scroll"><table><thead><tr><th>Date</th><th>Names</th><th>Change</th></tr></thead><tbody>
{{ROWS}}
  </tbody></table></div></details>
</section>

<section>
  <h2>What runs today</h2>
  <p>A native PC build plays: menus, creating, saving and loading worlds, mini game lobbies, controller and sound, with graphics redrawn on Vulkan. New features can be written as mods against typed game objects. Running mods on a real console is not done yet.</p>
</section>

<section>
  <h2>Recent changes</h2>
  <ul class="log">
{{RECENT}}
  </ul>
</section>

<footer class="note">Updated {{BUILT}}. Unofficial project, not affiliated with Mojang or Microsoft. No game code or assets are published.</footer>
</main>
<script>
(function () {
  var data = {{HISTORY}}, svg = document.getElementById('plot'), tip = document.getElementById('tip');
  if (!data.length) return;
  var NS = 'http://www.w3.org/2000/svg', points = [], marker;
  function el(name, attrs, text) {
    var e = document.createElementNS(NS, name);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    svg.appendChild(e);
    return e;
  }
  function draw() {
    svg.textContent = '';
    var W = svg.clientWidth, H = 200, left = 44, right = 46, top = 14, bottom = 24;
    var t = data.map(function (d) { return Date.parse(d[0]); });
    var t0 = t[0], span = Math.max(1, t[t.length - 1] - t0);
    var most = Math.max.apply(null, data.map(function (d) { return d[1]; }));
    var step = most > 2000 ? 1000 : most > 800 ? 500 : 200, max = Math.ceil(most / step) * step;
    function y(v) { return top + (H - top - bottom) * (1 - v / max); }
    for (var v = 0; v <= max; v += step) {
      el('line', { x1: left, x2: W - right, y1: y(v), y2: y(v), stroke: 'var(--line)' });
      el('text', { x: left - 6, y: y(v) + 4, 'text-anchor': 'end', fill: 'var(--muted)', 'font-size': 11 }, v.toLocaleString('en-US'));
    }
    points = data.map(function (d, i) { return [left + (W - left - right) * (t[i] - t0) / span, y(d[1])]; });
    var path = points.map(function (p, i) { return i ? 'H' + p[0] + 'V' + p[1] : 'M' + p[0] + ' ' + p[1]; }).join('');
    el('path', { d: path, fill: 'none', stroke: 'var(--named)', 'stroke-width': 2 });
    var last = points[points.length - 1];
    el('circle', { cx: last[0], cy: last[1], r: 4, fill: 'var(--named)' });
    el('text', { x: last[0] + 8, y: last[1] + 4, fill: 'var(--ink)', 'font-size': 12 }, data[data.length - 1][1].toLocaleString('en-US'));
    el('text', { x: left, y: H - 6, fill: 'var(--muted)', 'font-size': 11 }, data[0][0].slice(0, 10));
    el('text', { x: W - right, y: H - 6, 'text-anchor': 'end', fill: 'var(--muted)', 'font-size': 11 }, data[data.length - 1][0].slice(0, 10));
    marker = el('circle', { r: 5, fill: 'none', stroke: 'var(--ink)', 'stroke-width': 2, visibility: 'hidden' });
  }
  var index = data.length - 1;
  function show(i) {
    index = Math.max(0, Math.min(data.length - 1, i));
    var p = points[index];
    marker.setAttribute('cx', p[0]); marker.setAttribute('cy', p[1]); marker.setAttribute('visibility', 'visible');
    tip.textContent = data[index][0].slice(0, 10) + ': ' + data[index][1].toLocaleString('en-US') + ' names. ' + data[index][2];
    tip.style.display = 'block';
    tip.style.left = Math.max(0, Math.min(p[0] - 120, svg.clientWidth - 240)) + 'px';
    tip.style.top = (p[1] > 100 ? p[1] - 74 : p[1] + 14) + 'px';
  }
  function hide() { tip.style.display = 'none'; marker.setAttribute('visibility', 'hidden'); }
  svg.addEventListener('pointermove', function (e) {
    var x = e.clientX - svg.getBoundingClientRect().left, best = 0;
    points.forEach(function (p, i) { if (Math.abs(p[0] - x) < Math.abs(points[best][0] - x)) best = i; });
    show(best);
  });
  svg.addEventListener('pointerleave', hide);
  svg.addEventListener('blur', hide);
  svg.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowLeft') show(index - 1);
    if (e.key === 'ArrowRight') show(index + 1);
  });
  draw();
  window.addEventListener('resize', function () { draw(); tip.style.display = 'none'; });
})();
</script>
</body>
</html>
'''

if __name__ == '__main__':
    main()
