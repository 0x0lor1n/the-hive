#!/usr/bin/env python3
"""Score candidate load addresses of an EC image's code body.

    ec-base.py <image> [base ..]    default bases: 0xC0000 .. 0x118000

Per base, how self-consistent the body is when loaded there: the words that
are Thumb pointers (bit 0 set) into the body, how many of those land on a
target a branch also reaches, and how many branch targets start with a push.
The right base stands out in the last column; it is `load_va` of the board
file.

Reads the image and the board file. Writes nothing.
"""
import os
import struct
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecimage  # noqa: E402
from ecimage import board  # noqa: E402

TOOL = "ec-base"
BASES = [0xC0000, 0xD0000, 0xE0000, 0xF0000, 0x100000, 0x118000]


def is_prologue(body, base, addr):
    o = addr - base
    if o + 2 > len(body):
        return False
    h = struct.unpack_from("<H", body, o)[0]
    return (h & 0xFF00) == 0xB500 or h == 0xE92D or (h & 0xFE00) == 0xB400


def analyse(body, base, md):
    targets = set()
    insns = 0
    for ins in md.disasm(body, base):
        insns += 1
        if (ins.mnemonic.startswith("bl") or ins.mnemonic in ("b", "b.w")) \
                and ins.op_str.startswith("#"):
            t = int(ins.op_str[1:], 0)
            if base <= t < base + len(body):
                targets.add(t)
    ptrs = hits = 0
    for o in range(0, len(body) - 3, 4):
        w = struct.unpack_from("<I", body, o)[0]
        if base <= w < base + len(body) and w & 1:
            ptrs += 1
            if (w & ~1) in targets:
                hits += 1
    pro = sum(1 for t in targets if is_prologue(body, base, t))
    return insns, targets, ptrs, hits, pro


def main():
    a = sys.argv[1:]
    if not a:
        board.usage(__doc__)
    bases = BASES
    try:
        bases = [int(x, 0) for x in a[1:]] or BASES
    except ValueError:
        board.usage(__doc__)
    img = ecimage.Image(TOOL, a[0])
    body = img.b
    print(f"body {len(body):#x} bytes, file {img.off:#x}..{img.off + len(body):#x}")
    print(f"initial sp = {struct.unpack_from('<I', body, 8)[0]:#x}")
    md = img.md()
    for base in bases:
        insns, targets, ptrs, hits, pro = analyse(body, base, md)
        print(f"{base:#09x} insns {insns:7d} btargets {len(targets):6d} "
              f"prologue {pro:6d} thumbptrs {ptrs:6d} ptr->btarget {hits:6d}")


if __name__ == "__main__":
    main()
