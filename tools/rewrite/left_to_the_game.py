"""Writes the file for MCX_MOD_LEFT_TO_THE_GAME (runtime/main.cpp): rewritten methods that a run leaves to the game's own code.

usage: left_to_the_game.py PROGRAM FILE ADDRESS...      (addresses of the game's functions, hexadecimal)"""
import os, re, subprocess, sys


def places(program):
    """the program's functions by name; asking takes a while, so the answer is kept next to the program"""
    kept = program + '.functions'
    if not os.path.exists(kept) or os.path.getmtime(kept) < os.path.getmtime(program):
        found = subprocess.run(['nm', '--defined-only', program], capture_output=True, text=True, check=True).stdout
        with open(kept, 'w') as f: f.writelines(l + '\n' for l in found.split('\n') if re.search(r' [tT] (__imp__sub_|_Z12sub_|_Z18rewritten_|leaveToTheGame$)', l))
    return {l.split()[2]: l.split()[0] for l in open(kept)}


def main():
    program, file, *addresses = sys.argv[1:]
    where = places(program)
    with open(file, 'w') as f:
        f.write(where['leaveToTheGame'] + '\n')
        for a in addresses:
            behind = [n for n in where if n.startswith(f'_Z18rewritten_{a.upper()}')]          # the PC runtime has replaced the function itself and calls the rewrite
            rewritten = behind[0] if behind else next(n for n in where if n.startswith(f'_Z12sub_{a.upper()}'))
            f.write(f"{where[rewritten]} {where[f'__imp__sub_{a.upper()}']}\n")


if __name__ == '__main__': main()
