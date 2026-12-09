#!/usr/bin/env bash
# Adds Xbox 360 VMX128 instructions to the local Ghidra's PowerPC A2ALT language (the one
# XEXLoaderWV selects) and recompiles it. Idempotent. Needs third_party/XenonRecomp (for the
# opcode table) and third_party/ghidra.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tp="$root/third_party"
langs="$tp/ghidra/Ghidra/Processors/PowerPC/data/languages"
spec="$langs/ppc_64_isa_altivec_be.slaspec"
[ -f "$tp/XenonRecomp/thirdparty/disasm/ppc-dis.c" ] || git clone --depth 1 --recurse-submodules --shallow-submodules https://github.com/hedge-dev/XenonRecomp "$tp/XenonRecomp"
python3 -I "$root/tools/vmx128/gen_vmx128_sinc.py" "$tp/XenonRecomp/thirdparty/disasm/ppc-dis.c" > "$langs/vmx128.sinc"
# stvepx/stvepxl (e500 embedded vector stores, absent on Xenon) share encodings with the Cell
# lvrxl/lvlxl loads Xenon has: hide them only where XENON_VMX128 is defined (this spec).
python3 -I - "$langs/ppc_isa.sinc" <<'PY'
import re, sys
p = sys.argv[1]
s = open(p).read()
if "XENON_VMX128" not in s:
    for name in ("stvepx", "stvepxl"):
        pat = re.compile(r"(define pcodeop %sOp;\n:%s .*?\n\}[ \t]*\n)" % (name, name), re.S)
        s, n = pat.subn(r"@ifndef XENON_VMX128\n\1@endif\n", s, count=1)
        if n != 1:
            sys.exit(f"could not find {name} in {p}")
    open(p, "w").write(s)
PY
grep -q '@define XENON_VMX128' "$spec" || sed -i '0,/^@include/s//@define XENON_VMX128 "1"\n@include/' "$spec"
grep -q '@include "vmx128.sinc"' "$spec" || printf '\n# Xbox 360 VMX128 (added by tools/vmx128/install.sh)\n@include "vmx128.sinc"\n' >> "$spec"
export JAVA_HOME="$tp/jdk"
"$tp/ghidra/support/sleigh" "$spec" "$langs/ppc_64_isa_altivec_be.sla"
