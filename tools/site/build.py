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
sys.path.insert(0, HERE)
import rewrite_stats, test_results

AUTO = re.compile(r'(^|::)(vfunc_(off[0-9a-f]+_)?\d+|Function_[0-9A-Fa-f]+(_\d+)?|FUN_[0-9a-f]+|thunk_\w+)$')
SYSTEMS = [('Entity', 'Entities and mobs'), ('Block', 'Blocks'), ('Item', 'Items'), ('BlockEntity', 'Block entities')]
UNTIED = 'Not yet tied to a class'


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
            label = UNTIED
        counts[label][1] += 1
        counts[label][0] += not AUTO.search(name)
    order = [label for _, label in SYSTEMS] + ['Other classes', UNTIED]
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


def rewrite_history(complete, partial, functions_done, total):
    """[(when, functions rewritten, note)] kept in work/site/rewrite_history.tsv: one row each time the count changes"""
    path = os.path.join(WORK, 'site', 'rewrite_history.tsv')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = [l.rstrip('\n').split('\t') for l in open(path)] if os.path.exists(path) else []
    note = subprocess.run(['git', '-C', os.path.join(WORK, 'game'), 'log', '-1', '--format=%s'], capture_output=True, text=True).stdout.strip()
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    if not rows or int(rows[-1][2]) != functions_done or int(rows[-1][1]) != complete:
        rows.append([now, str(complete), str(functions_done), note or 'rewritten source updated'])
        open(path, 'w').write(''.join('\t'.join(r) + '\n' for r in rows))
    return [(r[0], int(r[2]), r[3]) for r in rows]


def rewrite_bar(label, s, widest):
    share = s['done'] / s['total'] if s['total'] else 0
    partly = f' · {s["partial"]:,} partly done' if s['partial'] else ''
    return (f'<li><div class="row"><span>{html.escape(label)}</span>'
            f'<span class="num"><b>{s["complete"]:,}</b> of {s["classes"]:,} classes complete{partly}</span></div>'
            f'<div class="track" style="width:{max(s["total"] / widest * 100, 4):.1f}%" role="img" '
            f'aria-label="{html.escape(label)}: {s["done"]:,} of {s["total"]:,} functions rewritten">'
            f'<div class="fill" style="width:{share * 100:.1f}%"></div></div>'
            f'<div class="sub num">{s["done"]:,} of {s["total"]:,} functions rewritten ({share:.0%})</div></li>')


def test_values():
    """the section about methods that behave differently from the game's code"""
    rows = test_results.results()
    now, whole = test_results.newest(rows).values(), test_results.totals(rows)
    tested, differing, unable = (sum(getattr(r, k) for r in now) for k in ('tested', 'different', 'unable'))
    return {
        'DIFFERENT': f'{differing:,}', 'TESTED': f'{tested:,}', 'UNABLE': f'{unable:,}', 'SAMESHARE': f'{(tested - differing - unable) / tested:.1%}' if tested else '0%',
        'TESTROWS': '\n'.join(f'<tr><td>{html.escape(r.system)}</td><td class="num"><b>{r.different:,}</b></td><td class="num">{r.unable:,}</td><td class="num">{r.tested:,}</td><td class="num">{r.runs}</td><td class="num">{r.when[:10]}</td></tr>' for r in now),
        'TESTHISTORY': '\n'.join(f'<tr><td class="num">{t.when[:10]}</td><td class="num">{html.escape(t.version)}</td><td class="num"><b>{t.different:,}</b></td><td class="num">{t.unable:,}</td><td class="num">{t.tested:,}</td><td class="num">{t.runs}</td></tr>' for t in whole),
    }


def main():
    glue = generated()
    systems, libraries = coverage()
    named = sum(n for _, n, _ in systems)
    in_page = sum(1 for _, address, _ in functions() if address.lower() in glue and not library(address))
    total = sum(t for _, _, t in systems)
    past = history()
    widest = max(t for _, _, t in systems)
    built = datetime.date.today().isoformat()
    r = rewrite_stats.stats()
    rs = r['systems']
    classes = sum(x['classes'] for x in rs.values()); complete = sum(x['complete'] for x in rs.values())
    partial = sum(x['partial'] for x in rs.values()); fdone = sum(x['done'] for x in rs.values()); ftotal = sum(x['total'] for x in rs.values())
    rwidest = max(x['total'] for x in rs.values())
    rhist = rewrite_history(complete, partial, fdone, ftotal)
    page = TEMPLATE
    wdone, wtotal = rewrite_stats.whole_game()
    values = {
        'WDONE': f'{wdone:,}', 'WTOTAL': f'{wtotal:,}', 'WLEFT': f'{wtotal - wdone:,}', 'WSHARE': f'{wdone / wtotal:.1%}', 'WSHARERAW': f'{wdone / wtotal * 100:.2f}',
        'PERCENT': f'{named / total:.0%}', 'PERCENTNUMBER': f'{named / total * 100:.0f}', 'PERCENTRAW': f'{named / total * 100:.2f}',
        'GLUE': f'{in_page:,}', 'LOGIC': f'{(named - in_page) / total:.1%}', 'NAMED': f'{named:,}', 'TOTAL': f'{total:,}', 'LEFT': f'{total - named:,}', 'LIBRARY': f'{libraries:,}',
        'BARS': '\n'.join(bar(label, n, t, widest) for label, n, t in systems),
        'HISTORY': json.dumps([[w, n, s] for w, n, s in past]).replace('<', '\\u003c'),
        'ROWS': '\n'.join(f'<tr><td>{w[:10]}</td><td class="num">{n:,}</td><td>{html.escape(s)}</td></tr>'
                          for w, n, s in past[-12:]),
        'RECENT': '\n'.join(f'<li><time>{d}</time><span>{html.escape(s)}</span></li>' for d, s in recent()),
        'BUILT': built, 'UNTIED': f'{next(t for label, _, t in systems if label == UNTIED):,}',
        'COMPLETE': f'{complete:,}', 'CLASSES': f'{classes:,}', 'PARTIAL': f'{partial:,}', 'FDONE': f'{fdone:,}', 'FTOTAL': f'{ftotal:,}',
        'FSHARE': f'{fdone / ftotal:.1%}', 'FSHARERAW': f'{fdone / ftotal * 100:.2f}', 'SKIPPED': f'{r["skipped"]:,}',
        'RBARS': '\n'.join(rewrite_bar(label, x, rwidest) for label, x in rs.items() if x['classes']),
        'NEAR': '\n'.join(f'<li><span><b>{html.escape(c)}</b></span><span class="num">{f} of {t} functions; left: {html.escape(", ".join(left[:4]))}{" …" if len(left) > 4 else ""}</span></li>' for c, f, t, left in r['near']),
        'RHISTORY': json.dumps([[w, n, note] for w, n, note in rhist]).replace('<', '\\u003c'),
        'RROWS': '\n'.join(f'<tr><td>{w[:10]}</td><td class="num">{n:,}</td><td>{html.escape(note)}</td></tr>' for w, n, note in rhist[-12:]),
    }
    values.update(test_values())
    for key, value in values.items():
        page = page.replace('{{' + key + '}}', value)
    out = os.path.join(WORK, 'site')
    os.makedirs(out, exist_ok=True)
    open(os.path.join(out, 'index.html'), 'w').write(page)
    print(f'{complete:,} of {classes:,} classes complete, {fdone:,} of {ftotal:,} functions rewritten; {named:,} of {total:,} named ({named / total:.1%}); {len(past)} history points '
          f'-> {os.path.join(out, "index.html")}')


TEMPLATE = '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Xbox 360 Edition decomp: C++ progress</title>
<meta name="claude:search" content="Progress page for an unofficial decompilation of Minecraft: Xbox 360 Edition into readable C++. Shows how much of the game's code is rewritten, a breakdown by system, the classes closest to done, and how many functions have been rewritten and verified.">
<link rel="preconnect" href="https://fonts.gstatic.com">
<link href="https://fonts.googleapis.com/css2?family=Silkscreen:wght@400;700&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>
/* one column: classes complete, systems, closest to done, growth, naming, what works, recent changes */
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
.sub { font-size: .8rem; color: var(--muted); margin-top: 3px; }
.fill { height: 100%; background: var(--named); border-radius: 0 3px 3px 0; }
.panel { background: var(--panel); border: 1px solid var(--line); padding: 16px; }
#chart { position: relative; }
#chart svg { display: block; width: 100%; height: 200px; }
#tip { position: absolute; pointer-events: none; background: var(--ink); color: var(--bg); font-size: .8rem; padding: 6px 8px; max-width: 240px; display: none; }
details { margin-top: 10px; font-size: .9rem; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
td, th { border-bottom: 1px solid var(--line); padding: 4px 10px 4px 0; text-align: left; vertical-align: top; }
a { color: inherit; }
.log li { display: flex; gap: 14px; padding: 7px 0; border-bottom: 1px solid var(--line); }
time { color: var(--muted); white-space: nowrap; font-variant-numeric: tabular-nums; }
summary:focus-visible, svg:focus-visible { outline: 2px solid var(--named); }
</style>
</head>
<body>
<main>
<header>
  <h1>Xbox 360 Edition decomp</h1>
  <p class="muted">Turning Minecraft: Xbox 360 Edition (title update 75) back into readable C++ that can be changed and brought forward to newer Java Edition features.</p>
  <div class="hero">{{WSHARE}}</div>
  <p><b class="num">{{WDONE}}</b> of the game's <span class="num">{{WTOTAL}}</span> functions are rewritten in C++. <span class="num">{{WLEFT}}</span> are left.</p>
  <div class="meter" role="img" aria-label="{{WSHARE}} of the game's functions rewritten"><div style="width:{{WSHARERAW}}%"></div></div>
  <p class="note">Correction of 2 January 2027: this page used to lead with {{FDONE}} of {{FTOTAL}} functions ({{FSHARE}}) and called the rewrite nearly finished. That counted only functions that belong to a known class, and left out constructors, destructors, templates, startup code and every function without a name. The number above counts all of the game's own code; libraries such as the sound system and Direct3D are not part of it. The game cannot be built from the C++ alone yet: what is not rewritten still runs as an automatic translation of the original program.</p>
  <p class="note">Of the <span class="num">{{CLASSES}}</span> known classes, <b class="num">{{COMPLETE}}</b> have every counted method rewritten and <span class="num">{{PARTIAL}}</span> some of them. Not all rewritten functions are proven to behave like the original: see <a href="#differing">methods that still differ</a>.</p>
</header>

<section>
  <h2>By system</h2>
  <ul class="systems">
{{RBARS}}
  </ul>
  <p class="note">Bar length is the number of functions; the filled part is rewritten. On 26 December 2026 the classes that used to be listed as "Everything else" were sorted into the systems, so several bars that stood at 100% show less than before; nothing was lost. These bars count only methods of known classes: constructors, destructors and functions without a class are in the number at the top of the page, not here.</p>
</section>

<section id="differing">
  <h2>Methods that still differ</h2>
  <p><b class="num">{{DIFFERENT}}</b> of <span class="num">{{TESTED}}</span> tested methods behave differently from the game's original code. {{SAMESHARE}} behave the same, and <span class="num">{{UNABLE}}</span> cannot be run on their own.</p>
  <div class="scroll"><table><thead><tr><th>System</th><th>Differ</th><th>Cannot be tested</th><th>Tested</th><th>Runs per method</th><th>Last test</th></tr></thead><tbody>
{{TESTROWS}}
  </tbody></table></div>
  <details><summary>Earlier full tests</summary><div class="scroll"><table><thead><tr><th>Date</th><th>Version</th><th>Differ</th><th>Cannot be tested</th><th>Tested</th><th>Runs per method</th></tr></thead><tbody>
{{TESTHISTORY}}
  </tbody></table></div></details>
  <p class="note">A test program runs each method and the game's original with the same inputs, then compares the results and every byte written. The more often a method is run with different inputs, the more faults show: tests with 40 runs found faults that those with 4 had missed, so the count can rise although the code got better. Since version 41 the test is much stricter: it also compares objects the code creates, everything written anywhere in memory, and every argument passed on. It found real faults in methods that earlier tests had called the same, such as ocean monuments, woodland mansions, shipwrecks and buried treasure never generating. Version 43 ran every method 40 times and listed 43 methods, but its test ignored some addresses passed between functions: of seven mistakes planted on purpose, it caught three. Version 45 tests every method again with a test that fills in more of what the original would and gives each thread the original's own memory pools, so its numbers are not directly comparable with earlier ones. Those that differed or could not run were tested again after repairs to the test: a method stays listed if it differs in any of those rounds, and counts as tested if at least one could run it. Version 46 adds rounds of up to 200 attempts for 272 methods that had hardly been tested. They found 4 differences, so version 45 was wrong to say that no tested method was known to differ. One was a real mistake, now fixed: the server cut the world's clock to 32 bits, which shows only after about 6.8 years of play. The other 3 came from the test's own invented data, and agree since it was repaired. Version 47 repeats the full test with new inputs. It first listed 3 methods that differ and 17 that could not run. One of the 3 was a real mistake: a mob that leaps at its target kept 1.2000000477 of its speed where the original keeps 1.2000000030. A new check then compared the decimal numbers written in 2,641 methods with those that the original loads, and found one more that no test had seen, a threshold of 0.0025 in place of 0.0025000002. Both are far too small to see in play, and fixed. The second of the 3 was stopped by a memory limit of the test and agrees since that was repaired. The last one, ConditionConnective::construct, went through an invented list that ran over the test's own stack. Version 48 gives it a proper list: it agrees in all 800 attempts with four sets of inputs, and a mistake planted in it is caught. No tested method is known to differ now. 9 methods cannot be tested and were only read against the original's machine code; 4 of them are seen running in normal play. Most of what disappeared from the list since version 44 was caused by the test's own invented inputs, such as a list that ends nowhere, and not by corrected code. <b>The same is not proof.</b> Of seven mistakes planted on purpose, the test catches five, so a method on this page can still hide one. Some methods are only tested lightly: 23 on fewer than five attempts in any one round, and 17 only up to the point where the test has to stop them. Reading one of the methods that cannot run turned up a mistake that no test had seen, in the rounding of a saved world's size, for negative sizes only; it is fixed. Values that already vary between runs of the original are left out of the comparison, and so are results that the code itself declares it does not return. Playing the game has turned up faults that this test missed, such as grass and leaves in wrong colours. The original and the rewrite were also run side by side on the same saved world. The loot of 44 kinds of mobs was identical, and potions gave the same effects. Of 855 generated chunks compared block by block, all 458 in the Nether and the End were identical, and 35 of the 397 in the Overworld differed. Two runs of the original also differ in 35 there, so this looks like normal variation, though a small mistake could hide in it. All 647 registered sounds were played in both: the same names, volumes and pitches reach the sound library. Whether every event in the game starts the right sound was not checked that way, and minigame rounds have not been played. All rewritten methods, entities, AI goals and block states included, are in this count.</p>
</section>

<section>
  <h2>Closest to complete</h2>
  <ul class="log">
{{NEAR}}
  </ul>
  <p class="note">Partly rewritten classes with the fewest functions left. The remaining ones are often awkward: unnamed, very long, or needing a part of the game that is not described yet.</p>
</section>

<section>
  <h2>Functions rewritten</h2>
  <div class="panel"><div id="chart"><svg id="plot" tabindex="0" aria-label="Functions rewritten over time; the table below lists the values"></svg><div id="tip"></div></div></div>
  <details><summary>Show as a table</summary><div class="scroll"><table><thead><tr><th>Date</th><th>Functions</th><th>Change</th></tr></thead><tbody>
{{RROWS}}
  </tbody></table></div></details>
</section>

<section>
  <details><summary>Naming progress (the groundwork)</summary>
  <p><b class="num">{{NAMED}}</b> of <span class="num">{{TOTAL}}</span> game functions have a name ({{PERCENT}}); <span class="num">{{LEFT}}</span> to go. <b class="num">{{GLUE}}</b> of the named functions are compiler-generated startup, shutdown and factory code; without them, <b class="num">{{LOGIC}}</b> are named. A further {{LIBRARY}} functions belong to third-party and platform libraries and are not being named.</p>
  <ul class="systems">
{{BARS}}
  </ul>
  <p class="note">Bar length is the number of functions; the filled part is named. A name can come from hand analysis, from matching Java Edition, or from a language model reading the code, and not every one is verified.</p>
  <div class="scroll"><table><thead><tr><th>Date</th><th>Names</th><th>Change</th></tr></thead><tbody>
{{ROWS}}
  </tbody></table></div>
  </details>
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
  var data = {{RHISTORY}}, svg = document.getElementById('plot'), tip = document.getElementById('tip');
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
    tip.textContent = data[index][0].slice(0, 10) + ': ' + data[index][1].toLocaleString('en-US') + ' functions rewritten. ' + data[index][2];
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
