#!/usr/bin/env python3
"""The results of the test harness, kept in work/site/test_results.tsv for the progress page.

    test_results.py                                   prints the newest result of every system
    test_results.py VERSION SYSTEM=FILE[,FILE...] ...   adds the results in the outputs of run_harness.sh"""
import collections, datetime, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, '..', '..', 'work', 'site', 'test_results.tsv')
SUMMARY = re.compile(r'^(\d+) methods: (\d+) identical .*?(\d+) different, (\d+) could not run', re.M)
VERDICT = re.compile(r'^(same|DIFFERENT|needs a world)\s+(\S+::\S+)', re.M)
RANK = {'needs a world': 1, 'same': 2, 'DIFFERENT': 3}              # which one counts when a method was tested more than once
Result = collections.namedtuple('Result', 'when version system tested same different unable')
Total = collections.namedtuple('Total', 'when version systems tested same different unable')


def results():
    if not os.path.exists(PATH): return []
    rows = [l.rstrip('\n').split('\t') for l in open(PATH) if l.strip()]
    return [Result(*r[:3], *map(int, r[3:])) for r in rows]


def newest(rows):
    """the last result of every system"""
    found = {}
    for r in rows: found[r.system] = r
    return found


def totals(rows):
    """one for each version of which every system was tested"""
    versions, everything = {}, set(newest(rows))
    for r in rows: versions.setdefault(r.version, {})[r.system] = r
    return [Total(max(r.when for r in v.values()), version, len(v), *(sum(getattr(r, k) for r in v.values()) for k in ('tested', 'same', 'different', 'unable')))
            for version, v in versions.items() if set(v) == everything]


def read(files, counted):
    """how many methods some outputs of the harness hold, each method once however often it was tested (counted: those another system has already)"""
    verdicts = {}
    for path in files:
        text = open(path, errors='replace').read()
        if not SUMMARY.search(text): sys.exit(f'{path}: the test did not finish, nothing recorded')
        for verdict, name in VERDICT.findall(text): verdicts[name] = max(verdicts.get(name, 0), RANK[verdict])
    for name in counted: verdicts.pop(name, None)
    counted |= set(verdicts)
    found = collections.Counter(verdicts.values())
    return len(verdicts), found[RANK['same']], found[RANK['DIFFERENT']], found[RANK['needs a world']]


def main():
    if len(sys.argv) > 1:
        now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
        counted = set()
        new = [Result(now, sys.argv[1], system, *read(files.split(','), counted)) for system, files in (a.split('=', 1) for a in sys.argv[2:])]
        replaced = {(r.version, r.system) for r in new}
        rows = [r for r in results() if (r.version, r.system) not in replaced] + new
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        with open(PATH, 'w') as f: f.writelines('\t'.join(map(str, r)) + '\n' for r in rows)
    for r in newest(results()).values(): print(f'{r.system:18}{r.version:8}{r.tested:6} tested {r.same:6} the same {r.different:5} differ {r.unable:5} not testable')
    for t in totals(results()): print(f'{t.version}: {t.different:,} of {t.tested:,} differ, {t.unable:,} not testable')


if __name__ == '__main__': main()
