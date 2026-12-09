#!/usr/bin/env python3
"""Inspect a decrypted, uncompressed XEX2 and verify its image against the header.

The XEX security info holds a chain of page descriptors whose SHA-1 digests cover
every section of the image, anchored in the (RSA-signed) header's section digest. If every link matches, the image is byte-identical to what
the original signed executable describes.

    xexinfo.py FILE.xex [--extract-pe OUT.exe]
"""
import argparse
import hashlib
import struct
import sys

# Optional header keys (low byte: size in dwords, 0xFF = variable, 0/1 = value inline)
KEY_FILE_FORMAT_INFO = 0x000003FF
KEY_ENTRY_POINT = 0x00010100
KEY_IMAGE_BASE = 0x00010201
KEY_ORIGINAL_PE_NAME = 0x000183FF
KEY_EXECUTION_INFO = 0x00040006


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xex")
    ap.add_argument("--extract-pe", metavar="OUT")
    a = ap.parse_args()
    b = open(a.xex, "rb").read()
    if b[:4] != b"XEX2":
        sys.exit("not an XEX2 file")
    flags, hdr_size, _, sec_off, nopt = struct.unpack_from(">IIIII", b, 4)
    opts = {}
    for i in range(nopt):
        k, v = struct.unpack_from(">II", b, 0x18 + i * 8)
        opts[k] = v

    ffi = opts[KEY_FILE_FORMAT_INFO]
    enc, comp = struct.unpack_from(">HH", b, ffi + 4)
    print(f"header size     {hdr_size:#x}, module flags {flags:#x}")
    print(f"encryption      {['none', 'normal'][enc] if enc < 2 else enc}, compression "
          f"{['none', 'basic', 'normal', 'delta'][comp] if comp < 4 else comp}")
    if enc or comp != 0:
        sys.exit("file is encrypted or compressed; run it through xexpatch first")

    s = sec_off
    image_size = struct.unpack_from(">I", b, s + 4)[0]
    image_flags, load = struct.unpack_from(">II", b, s + 0x10C)
    section_digest = b[s + 0x114:s + 0x128]
    page_count = struct.unpack_from(">I", b, s + 0x180)[0]
    page_size = 0x1000 if image_flags & 0x10000000 else 0x10000
    load = opts.get(KEY_IMAGE_BASE, load)
    ep = opts[KEY_ENTRY_POINT]
    exec_info = opts.get(KEY_EXECUTION_INFO)
    print(f"load address    {load:#010x}, image size {image_size:#x}, entry point {ep:#010x}")
    if exec_info:
        media, ver, basever, tid = struct.unpack_from(">IIII", b, exec_info)
        def v(x):
            return f"{x >> 28}.{(x >> 24) & 15}.{(x >> 8) & 0xFFFF}.{x & 0xFF}"
        print(f"title id        {tid:08X}, version {v(ver)} (base {v(basever)})")
    if KEY_ORIGINAL_PE_NAME in opts:
        o = opts[KEY_ORIGINAL_PE_NAME]
        n = struct.unpack_from(">I", b, o)[0]
        print(f"original name   {b[o + 4:o + n].split(b'\0')[0].decode()}")

    image = b[hdr_size:hdr_size + image_size]
    if len(image) != image_size:
        sys.exit(f"image truncated: {len(image):#x} of {image_size:#x} bytes")
    descs = [b[s + 0x184 + i * 24:s + 0x184 + (i + 1) * 24] for i in range(page_count)]
    # Hash chain: the header's section digest is SHA-1(section 0 + descriptor 0), and
    # descriptor i's digest is SHA-1(section i+1 + descriptor i+1). The last one is zero.
    ok, expect, off = bool(descs), section_digest, 0
    for i, d in enumerate(descs):
        npages = struct.unpack_from(">I", d, 0)[0] >> 4
        chunk = image[off:off + npages * page_size]
        if hashlib.sha1(chunk + d).digest() != expect:
            ok = False
            print(f"section {i} at {load + off:#010x} fails its hash")
            break
        expect = d[4:24]
        off += npages * page_size
    print(f"page hashes     {'all ' + str(page_count) + ' sections verified' if ok else 'FAILED'}")

    if a.extract_pe:
        if image[:2] != b"MZ":
            sys.exit("image does not start with a PE header")
        open(a.extract_pe, "wb").write(image)
        print(f"wrote PE image to {a.extract_pe}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
