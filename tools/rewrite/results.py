"""Which register the callers of a function take its result from: r3 (a whole number or an address) or f1 (a floating point number).

A function that only goes on to another one leaves something in both; what those that call it do next tells which one is meant."""
import collections, re

from machine import save_helper

FAR = 14                                  # lines after a call to look at


def read_next(lines, at):
    """the result registers that are read after a line before anything else is put in them"""
    found, open_ = set(), {'f1', 'r3'}
    for line in lines[at + 1:at + FAR]:
        operation, _, rest = line.partition(' ')
        if operation == 'L' or operation.startswith('b'): break
        operands = rest.split(',')
        only_reads = operation.startswith(('st', 'cmp', 'fcmp', 'mt'))
        read = rest if only_reads else ','.join(operands[1:])
        found |= {r for r in open_ if re.search(rf'\b{r}\b', read)}
        if not only_reads: open_.discard(operands[0])
        if not open_: break
    return found


def survey(machine):
    """function -> how often its callers read each of the two registers"""
    found = collections.defaultdict(collections.Counter)
    for lines in machine.lines.values():
        for i, line in enumerate(lines):
            if not line.startswith('bl '): continue
            target = int(line.split('0x')[1], 16)
            if not save_helper(target): found[target].update(read_next(lines, i))
    return found
