#!/bin/sh
# compile_stale.sh OBJECT SOURCE COMPILER-COMMAND...
# Compiles SOURCE into OBJECT unless OBJECT is newer than the source and than every file it included the last time
# (the compiler writes OBJECT's .d file). Runs inside the build container; several run side by side.
o=$1; src=$2; shift 2
d=${o%.o}.d
if [ -f "$o" ] && [ -f "$d" ] && [ "$o" -nt "$src" ]; then
    stale=
    for dep in $(sed -e 's/\\$//' -e 's/^[^:]*://' "$d"); do
        [ "$dep" -nt "$o" ] && { stale=1; break; }
    done
    [ -z "$stale" ] && exit 0
fi
exec "$@" -MMD -MF "$d" -c "$src" -o "$o"
