#!/usr/bin/env python3
"""List and extract files from Xbox 360 STFS packages (CON / LIVE / PIRS).

Every data block read is checked against the SHA-1 in its level-0 hash table,
so a successful extraction is a verified one.

    stfs.py info    PACKAGE
    stfs.py list    PACKAGE
    stfs.py extract PACKAGE OUTDIR [NAME ...]
"""
import argparse
import hashlib
import os
import struct
import sys

BLOCK = 0x1000
PER_TABLE = 0xAA          # hash entries per hash table
PER_L1 = 0xAA * 0xAA      # 0x70E4 data blocks covered by one level-1 table


def int24_le(b, o):
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16)


def int24_be(b, o):
    return (b[o] << 16) | (b[o + 1] << 8) | b[o + 2]


class StfsError(Exception):
    pass


class Package:
    def __init__(self, path):
        self.f = open(path, "rb")
        self.f.seek(0, os.SEEK_END)
        self.size = self.f.tell()
        self.f.seek(0)
        h = self.f.read(0x971A)
        self.magic = h[:4]
        if self.magic not in (b"CON ", b"LIVE", b"PIRS"):
            raise StfsError(f"not an STFS package (magic {self.magic!r})")
        self.header_size = struct.unpack_from(">I", h, 0x340)[0]
        self.content_type = struct.unpack_from(">I", h, 0x344)[0]
        self.media_id, self.version, self.base_version, self.title_id = struct.unpack_from(">IIII", h, 0x354)
        self.display_name = h[0x411:0x411 + 0x80].decode("utf-16-be", "ignore").split("\0")[0]
        self.title_name = h[0x1691:0x1691 + 0x80].decode("utf-16-be", "ignore").split("\0")[0]
        vd = h[0x379:0x379 + 0x24]
        if struct.unpack_from(">I", h, 0x3A9)[0] != 0:
            raise StfsError("SVOD packages are not supported")
        self.block_separation = vd[2]
        self.ft_block_count = struct.unpack_from("<H", vd, 3)[0]
        self.ft_block = int24_le(vd, 5)
        self.top_hash = vd[8:28]
        self.alloc_blocks, self.unalloc_blocks = struct.unpack_from(">II", vd, 28)
        # "female" packages (read-only, e.g. LIVE/PIRS from Microsoft) keep one copy
        # of each hash table; "male" ones keep two and a status bit picks the live one.
        self.sex = (~self.block_separation) & 1
        if self.sex != 0:
            raise StfsError("packages with dual hash tables are not supported yet")
        self.first_table = (self.header_size + 0xFFF) & ~0xFFF
        self._table_cache = {}
        self.files = self._read_file_table()

    # --- block addressing (layout: hash tables interleaved ahead of the data they cover)
    def _backing_block(self, n):
        s = self.sex
        r = (((n + PER_TABLE) // PER_TABLE) << s) + n
        if n < PER_TABLE:
            return r
        if n < PER_L1:
            return r + (((n + PER_L1) // PER_L1) << s)
        return (1 << s) + r + (((n + PER_L1) // PER_L1) << s)

    def _l0_table_block(self, n):
        s = self.sex
        step0 = 0xAB if s == 0 else 0xAC
        if n < PER_TABLE:
            return 0
        num = (n // PER_TABLE) * step0
        num += ((n // PER_L1) + 1) << s
        if n // PER_L1 == 0:
            return num
        return num + (1 << s)

    def _hash_entry(self, n):
        tb = self._l0_table_block(n)
        table = self._table_cache.get(tb)
        if table is None:
            self.f.seek(self.first_table + tb * BLOCK)
            table = self.f.read(BLOCK)
            if len(self._table_cache) > 64:
                self._table_cache.clear()
            self._table_cache[tb] = table
        o = (n % PER_TABLE) * 0x18
        e = table[o:o + 0x18]
        return e[:20], e[20], int24_be(e, 21)  # sha1, status, next block

    def read_block(self, n):
        if n >= self.alloc_blocks:
            raise StfsError(f"block {n:#x} beyond allocated count {self.alloc_blocks:#x}")
        self.f.seek(self.first_table + self._backing_block(n) * BLOCK)
        data = self.f.read(BLOCK)
        sha, _, nxt = self._hash_entry(n)
        if hashlib.sha1(data).digest() != sha:
            raise StfsError(f"hash mismatch on block {n:#x}")
        return data, nxt

    def chain(self, start, count, consecutive):
        n = start
        for i in range(count):
            data, nxt = self.read_block(n)
            yield data
            n = n + 1 if consecutive else nxt

    # --- file table
    def _read_file_table(self):
        raw = b"".join(self.chain(self.ft_block, self.ft_block_count, False))
        entries = []
        for i in range(0, len(raw), 0x40):
            e = raw[i:i + 0x40]
            flags = e[0x28]
            nlen = flags & 0x3F
            if nlen == 0:
                continue
            entries.append({
                "index": i // 0x40,
                "name": e[:nlen].decode("latin-1"),
                "dir": bool(flags & 0x80),
                "consecutive": bool(flags & 0x40),
                "blocks": int24_le(e, 0x29),
                "start": int24_le(e, 0x2F),
                "parent": struct.unpack_from(">h", e, 0x32)[0],
                "size": struct.unpack_from(">I", e, 0x34)[0],
            })
        by_index = {e["index"]: e for e in entries}
        for e in entries:
            parts, p = [e["name"]], e["parent"]
            while p != -1:
                parts.append(by_index[p]["name"])
                p = by_index[p]["parent"]
            e["path"] = "/".join(reversed(parts))
        return entries

    def extract(self, entry, out_path):
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        remaining = entry["size"]
        with open(out_path, "wb") as o:
            for data in self.chain(entry["start"], entry["blocks"], entry["consecutive"]):
                o.write(data[:min(remaining, BLOCK)])
                remaining -= BLOCK
                if remaining <= 0:
                    break


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["info", "list", "extract"])
    ap.add_argument("package")
    ap.add_argument("outdir", nargs="?")
    ap.add_argument("names", nargs="*", help="only extract these paths (default: all)")
    a = ap.parse_args()
    try:
        pkg = Package(a.package)
    except StfsError as e:
        sys.exit(f"{a.package}: {e}")
    if a.cmd == "info":
        print(f"magic        {pkg.magic.decode()}")
        print(f"title        {pkg.title_name} ({pkg.title_id:08X})")
        print(f"display name {pkg.display_name}")
        print(f"content type {pkg.content_type:08X}")
        print(f"blocks       {pkg.alloc_blocks} allocated, {len(pkg.files)} entries")
    elif a.cmd == "list":
        for e in pkg.files:
            print(f"{'d' if e['dir'] else '-'} {e['size']:>12}  {e['path']}")
    else:
        if not a.outdir:
            sys.exit("extract needs OUTDIR")
        want = set(a.names)
        for e in pkg.files:
            if e["dir"] or (want and e["path"] not in want):
                continue
            pkg.extract(e, os.path.join(a.outdir, e["path"]))
            print(f"extracted {e['path']} ({e['size']} bytes)")


if __name__ == "__main__":
    main()
