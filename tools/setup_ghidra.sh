#!/usr/bin/env bash
# Downloads a JDK (Ghidra 12.x needs 25+), Ghidra and the XEXLoaderWV extension into third_party/ (git-ignored).
# Versions are pinned here so analysis is reproducible; bump them together.
set -euo pipefail
GHIDRA_VERSION=12.2
GHIDRA_ZIP=ghidra_12.2_PUBLIC_20261016.zip
XEXLOADER_ZIP=ghidra_12.2_PUBLIC_20261117_XEXLoaderWV.zip
JDK_MAJOR=25

root="$(cd "$(dirname "$0")/.." && pwd)"
tp="$root/third_party"
mkdir -p "$tp/downloads"
cd "$tp/downloads"

if [ ! -x "$tp/jdk/bin/java" ]; then
    curl -fL -o jdk.tar.gz "https://api.adoptium.net/v3/binary/latest/$JDK_MAJOR/ga/linux/x64/jdk/hotspot/normal/eclipse"
    rm -rf "$tp/jdk" && mkdir "$tp/jdk" && tar -xzf jdk.tar.gz -C "$tp/jdk" --strip-components=1
fi

if [ ! -x "$tp/ghidra/support/analyzeHeadless" ]; then
    curl -fL -o "$GHIDRA_ZIP" "https://github.com/NationalSecurityAgency/ghidra/releases/download/Ghidra_${GHIDRA_VERSION}_build/$GHIDRA_ZIP"
    rm -rf "$tp/ghidra_extract" && unzip -q "$GHIDRA_ZIP" -d "$tp/ghidra_extract"
    rm -rf "$tp/ghidra" && mv "$tp/ghidra_extract"/ghidra_* "$tp/ghidra" && rmdir "$tp/ghidra_extract"
fi

if [ ! -d "$tp/ghidra/Ghidra/Extensions/XEXLoaderWV" ]; then
    curl -fL -o "$XEXLOADER_ZIP" "https://github.com/zeroKilo/XEXLoaderWV/releases/download/$GHIDRA_VERSION/$XEXLOADER_ZIP"
    unzip -q -o "$XEXLOADER_ZIP" -d "$tp/ghidra/Ghidra/Extensions"
fi

# Point Ghidra at the bundled JDK.
sed -i "s|^#\?JAVA_HOME_OVERRIDE=.*|JAVA_HOME_OVERRIDE=$tp/jdk|" "$tp/ghidra/support/launch.properties"
# Xbox 360 VMX128 vector instructions for the PowerPC language XEXLoaderWV uses.
"$root/tools/vmx128/install.sh"
# __thiscall prototype so class methods get a typed `this` parameter.
python3 -I "$root/tools/cspec/add_thiscall.py" "$tp/ghidra/Ghidra/Processors/PowerPC/data/languages/ppc_64_32.cspec"

"$tp/jdk/bin/java" -version 2>&1 | head -1
ls "$tp/ghidra/Ghidra/Extensions"
echo "Ghidra ready: $tp/ghidra/ghidraRun"
