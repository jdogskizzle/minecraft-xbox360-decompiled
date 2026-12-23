#!/bin/sh
# Compiles and links the runtime, the mods and the rewritten game source; runs inside the build container (cwd: the
# recomp output folder) and is started by build_runtime.sh, which sets the MCX_* variables.
set -e
o=$MCX_OBJ
mkdir -p $o/runtime $o/mods $o/game gen
$MCX_CXX -c stubs.cpp -o $o/stubs.o
[ "$o" = obj_trace ] && $MCX_CXX -I "$MCX_ROOT/tools/trace" -c "$MCX_ROOT/tools/trace/trace.cpp" -o $o/trace.o
# shader headers: rewritten only when their text changes, so that what includes them is not rebuilt for nothing
for sh in "$MCX_ROOT"/runtime/shaders/*.vert "$MCX_ROOT"/runtime/shaders/*.frag; do
    n=$(basename $sh | tr . _)
    glslangValidator -V --quiet --vn $n -o gen/$n.h.new $sh
    if cmp -s gen/$n.h.new gen/$n.h; then rm gen/$n.h.new; else mv gen/$n.h.new gen/$n.h; fi
done
# every source with the object it becomes
list=$(mktemp)
for f in "$MCX_ROOT"/runtime/*.cpp; do echo "$f $o/runtime/$(basename $f .cpp).o"; done > $list
for f in "$MCX_ROOT"/mods/*.cpp; do echo "$f $o/mods/$(basename $f .cpp).o"; done >> $list
for f in $(find gen/game_src/src -name '*.cpp' 2>/dev/null) gen/game/glue/*.cpp; do
    [ -e $f ] && echo "$f $o/game/$(echo ${f%.cpp} | tr / _).o"
done >> $list
# objects whose source is gone must not stay in the link
for f in $o/game/*.o; do
    [ -e $f ] || continue
    grep -q " $f\$" $list || rm -f $f ${f%.o}.d
done
# the files are compiled side by side
cat $list | xargs -P $MCX_JOBS -L 1 sh -c '
    src=$0; obj=$1
    case $src in gen/*) extra="-I gen/game_src/headers -DMCX_GAME_SOURCE";; *) extra="";; esac
    '"$MCX_ROOT"'/tools/recomp/compile_stale.sh $obj $src $MCX_CXX $MCX_RT $extra'
rm -f $list
clang++ -fuse-ld=lld $o/*.o $o/runtime/*.o $o/mods/*.o $o/game/*.o "$MCX_XR/build/XenonUtils/libXenonUtils.a" -lvulkan -lSDL3 -lpthread -o $MCX_BINARY
ls -la $MCX_BINARY
