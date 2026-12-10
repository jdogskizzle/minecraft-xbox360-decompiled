# Sourced by the Ghidra scripts: loads config.env and applies the machine's resource limits.
# Both limits are required, so a run never silently uses all of a machine's memory or cores.
#   MCX_GHIDRA_MAXMEM   Java heap for headless Ghidra, e.g. 8G
#   MCX_GHIDRA_THREADS  worker threads (and so parallel native decompiler processes)
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[ -f "$root/config.env" ] && { set -a; . "$root/config.env"; set +a; }
: "${MCX_WORK_DIR:?set MCX_WORK_DIR (see config.example.env)}"
: "${MCX_GHIDRA_MAXMEM:?set MCX_GHIDRA_MAXMEM in config.env (see config.example.env)}"
: "${MCX_GHIDRA_THREADS:?set MCX_GHIDRA_THREADS in config.env (see config.example.env)}"
work="$(cd "$root" && realpath -m "$MCX_WORK_DIR")"
export JAVA_HOME="$root/third_party/jdk" PATH="$root/third_party/jdk/bin:$PATH"
export GHIDRA_HEADLESS_MAXMEM="$MCX_GHIDRA_MAXMEM"
# Ghidra sizes its thread pools (including the parallel decompiler's) from this property.
export JAVA_TOOL_OPTIONS="-Dcpu.core.override=$MCX_GHIDRA_THREADS ${JAVA_TOOL_OPTIONS:-}"
