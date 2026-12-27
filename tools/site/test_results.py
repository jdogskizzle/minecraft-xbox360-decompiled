#!/usr/bin/env python3
"""The results of the test harness, kept in work/site/test_results.tsv for the progress page.

    test_results.py                                   prints the newest result of every system
    test_results.py VERSION SYSTEM=FILE[,FILE...][:NEWER] ...   adds the results in the outputs of run_harness.sh

What a NEWER output says about a method replaces what the others say: a test of only the classes that changed since.
With no SYSTEM (=FILE) nothing is added: the methods in it are left out of those after it, being counted with a system tested earlier."""
import collections, datetime, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, '..', '..', 'work', 'site', 'test_results.tsv')
SUMMARY = re.compile(r'^(\d+) methods: (\d+) identical .*?(\d+) different, (\d+) could not run', re.M)
RUNS = re.compile(r'^\d+ rewritten methods, (\d+) runs each', re.M)
VERDICT = re.compile(r'^(same|DIFFERENT|needs a world)\s+(\S+::\S+)', re.M)
RANK = {'needs a world': 1, 'same': 2, 'DIFFERENT': 3}              # which one counts when a method was tested more than once
Result = collections.namedtuple('Result', 'when version system tested same different unable runs')
Total = collections.namedtuple('Total', 'when version systems tested same different unable runs')


def results():
    if not os.path.exists(PATH): return []
    rows = [l.rstrip('\n').split('\t') for l in open(PATH) if l.strip()]
    return [Result(*r[:3], *map(int, r[3:]), *([4] if len(r) == 7 else [])) for r in rows]          # the first tests ran each method four times


def newest(rows):
    """the last result of every system"""
    found = {}
    for r in rows: found[r.system] = r
    return found


def totals(rows):
    """one for each version of which every system was tested that there were tests of by then"""
    versions, everything, by_then = {}, set(), {}
    for r in rows:
        versions.setdefault(r.version, {})[r.system] = r
        everything.add(r.system); by_then[r.version] = set(everything)
    return [Total(max(r.when for r in v.values()), version, len(v), *(sum(getattr(r, k) for r in v.values()) for k in ('tested', 'same', 'different', 'unable')), min(r.runs for r in v.values()))
            for version, v in versions.items() if set(v) == by_then[version]]


def read(files, counted):
    """how many methods some outputs of the harness hold, each method once however often it was tested (counted: those another system has already)"""
    verdicts, runs = {}, []
    files, _, newer = files.partition(':')
    for path in files.split(',') + ([newer] if newer else []):
        text = open(path, errors='replace').read()
        if not SUMMARY.search(text): sys.exit(f'{path}: the test did not finish, nothing recorded')
        found = {}
        for verdict, name in VERDICT.findall(text): found[name] = max(found.get(name, 0), RANK[verdict])
        for name, rank in found.items():
            if path != newer: verdicts[name] = max(verdicts.get(name, 0), rank)
            elif name in verdicts: verdicts[name] = rank
        runs.append(int(RUNS.search(text)[1]))
    for name in counted: verdicts.pop(name, None)
    counted |= set(verdicts)
    found = collections.Counter(verdicts.values())
    return len(verdicts), found[RANK['same']], found[RANK['DIFFERENT']], found[RANK['needs a world']], min(runs)


def main():
    if len(sys.argv) > 1:
        now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
        counted = set()
        new = [Result(now, sys.argv[1], system, *read(files, counted)) for system, files in (a.split('=', 1) for a in sys.argv[2:])]
        new = [r for r in new if r.system]
        replaced = {(r.version, r.system) for r in new}
        rows = [r for r in results() if (r.version, r.system) not in replaced] + new
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        with open(PATH, 'w') as f: f.writelines('\t'.join(map(str, r)) + '\n' for r in rows)
    for r in newest(results()).values(): print(f'{r.system:18}{r.version:8}{r.tested:6} tested {r.same:6} the same {r.different:5} differ {r.unable:5} not testable, {r.runs} runs each')
    for t in totals(results()): print(f'{t.version}: {t.different:,} of {t.tested:,} differ, {t.unable:,} not testable')


if __name__ == '__main__': main()
