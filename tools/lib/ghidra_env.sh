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
# Ghidra sizes its thread pools (including the parallel decompiler's) from cpu.core.override.
# launch.properties passes an empty -Dcpu.core.override=, so it must come later on the JVM
# command line: analyzeHeadless appends GHIDRA_HEADLESS_JAVA_OPTIONS after it.
export GHIDRA_HEADLESS_JAVA_OPTIONS="-Dcpu.core.override=$MCX_GHIDRA_THREADS ${GHIDRA_HEADLESS_JAVA_OPTIONS:-}"

# Hard caps enforced by the OS (systemd user scope), whatever Ghidra does internally:
#   MCX_CPU_QUOTA   total CPU time across all cores, e.g. 200% = two cores' worth
#   MCX_MEMORY_MAX  memory ceiling for everything the run starts (JVM + native decompilers)
# The run also gets the lowest CPU and I/O priority. Two machine crashes under combined GPU
# and CPU load led to these; keep them conservative.
: "${MCX_CPU_QUOTA:?set MCX_CPU_QUOTA in config.env (see config.example.env)}"
: "${MCX_MEMORY_MAX:?set MCX_MEMORY_MAX in config.env (see config.example.env)}"
run_limited() {
    systemd-run --user --scope --quiet \
        -p CPUQuota="$MCX_CPU_QUOTA" -p MemoryMax="$MCX_MEMORY_MAX" -p MemorySwapMax=0 \
        nice -n 19 ionice -c 3 "$@"
}

# Which build to work on (optional, default tu75):
#   tu75  the patched TU75 executable; the symbol database in symbols/ applies to it
#   base  the original base-game executable (encrypted XEX, decrypted by the loader);
#         kept in its own Ghidra project and output folder, without the TU75 symbol files
MCX_TARGET="${MCX_TARGET:-tu75}"
case "$MCX_TARGET" in
    tu75) target_xex="$work/default_tu75.xex"; target_program="default_tu75.xex"
          target_project="$work/ghidra"; target_decomp="$work/decomp"; target_symbols=1 ;;
    base) target_xex="$work/base/default.xex"; target_program="default.xex"
          target_project="$work/ghidra_base"; target_decomp="$work/decomp_base"; target_symbols=0 ;;
    *) echo "MCX_TARGET must be tu75 or base" >&2; exit 1 ;;
esac
