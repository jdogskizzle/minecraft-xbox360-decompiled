// Apply a title-update delta patch (.xexp) to a base XEX, writing a decrypted,
// decompressed XEX ready for analysis. Thin CLI over XenonRecomp's XexPatcher.
#include <cstdio>
#include "xex_patcher.h"

int main(int argc, char** argv)
{
    if (argc != 4)
    {
        std::fprintf(stderr, "usage: %s BASE.xex PATCH.xexp OUT.xex\n", argv[0]);
        return 2;
    }
    static const char* names[] = { "Success", "FileOpenFailed", "FileWriteFailed", "XexFileUnsupported",
        "XexFileInvalid", "PatchFileInvalid", "PatchIncompatible", "PatchFailed", "PatchUnsupported" };
    auto r = XexPatcher::apply(argv[1], argv[2], argv[3]);
    std::printf("%s\n", names[(int)r]);
    return r == XexPatcher::Result::Success ? 0 : 1;
}
