#!/usr/bin/env python3
"""Disassembly, cross-references and searches over the code of an EC image.

    ec-re.py <image> d <va> [n]     disassemble n bytes (default 0x80) from a VA
    ec-re.py <image> f <va>         one function: linear until pop {.., pc} or bx lr
    ec-re.py <image> x <value>      literal-pool words and immediates equal to a 32-bit value
    ec-re.py <image> s <hex|text>   byte or ASCII search, hits as VAs
    ec-re.py <image> c <va> [ctx]   bl / b callers of va, ctx bytes (default 0x40) ahead of each
    ec-re.py <image> full           the whole image as one listing, literals resolved

<image> is an EC region slice or a full dump of this board. The body loads at
the board file's load_va (`ec-base.py` derives it). An even number of hex
digits given to `s` is bytes, anything else text. `full` decodes the M-profile
system instructions (mrs, msr); the other modes print them as data.

Reads the image and the board file. Writes nothing.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecimage  # noqa: E402
from ecimage import board  # noqa: E402

TOOL = "ec-re"
ARGS = {"d": (1, 2), "f": (1, 1), "x": (1, 1), "s": (1, 1), "c": (1, 2), "full": (0, 0)}


def disasm(img, va, n, stop_at_return=False):
    off = va - img.base
    for ins in img.md().disasm(img.b[off:off + n], va):
        w = img.literal(ins)
        lit = "" if w is None else f"   ; = {w:#x}"
        print(f"{ins.address:#08x}  {ins.bytes.hex():<8} {ins.mnemonic:<8} {ins.op_str}{lit}")
        if stop_at_return and (ins.mnemonic.startswith("pop") and "pc" in ins.op_str
                               or ins.op_str == "lr" and ins.mnemonic == "bx"):
            break


def xrefs(img, val):
    for va in img.lits(val):
        print(f"literal  va {va:#08x} (file {va - img.base + img.off:#x})")
    for ins in img.md().disasm(img.b, img.base):
        if f"#{val:#x}" in ins.op_str or f"#{val}" in ins.op_str.split(", "):
            print(f"imm      va {ins.address:#08x}  {ins.mnemonic} {ins.op_str}")


def search(img, pat):
    raw = bytes.fromhex(pat) if all(c in "0123456789abcdefABCDEF" for c in pat) \
        and len(pat) % 2 == 0 else pat.encode()
    i = img.b.find(raw)
    while i >= 0:
        print(f"va {i + img.base:#08x} (file {i + img.off:#x})  {img.b[i:i + 48]!r}")
        i = img.b.find(raw, i + 1)


def callers(img, target, ctx):
    hits = []
    for ins in img.md().disasm(img.b, img.base):
        if (ins.mnemonic.startswith("bl") or ins.mnemonic in ("b", "b.w")) \
                and ins.op_str == f"#{target:#x}":
            hits.append(ins.address)
    for a in hits:
        print(f"=== caller {a:#08x}")
        disasm(img, max(img.base, a - ctx), ctx + 4)
    print(f"{len(hits)} caller(s)")


def full(img):
    for ins in img.md(mclass=True).disasm(img.b, img.base):
        w = img.literal(ins) if ins.mnemonic.startswith("ldr") else None
        print(f"{ins.address:#x}  {ins.mnemonic} {ins.op_str}" + ("" if w is None else f"   ; = {w:#x}"))


def number(s):
    try:
        return int(s, 0)
    except ValueError:
        board.usage(__doc__)


def main():
    a = sys.argv[1:]
    if len(a) < 2 or a[1] not in ARGS or not ARGS[a[1]][0] <= len(a) - 2 <= ARGS[a[1]][1]:
        board.usage(__doc__)
    mode = a[1]
    n = a[2:] if mode == "s" else [number(x) for x in a[2:]]
    img = ecimage.Image(TOOL, a[0])
    if mode == "d":
        disasm(img, img.need(n[0]), n[1] if len(n) > 1 else 0x80)
    elif mode == "f":
        disasm(img, img.need(n[0]), 0x400, stop_at_return=True)
    elif mode == "x":
        xrefs(img, n[0])
    elif mode == "s":
        search(img, n[0])
    elif mode == "c":
        callers(img, img.need(n[0]), n[1] if len(n) > 1 else 0x40)
    else:
        full(img)


if __name__ == "__main__":
    main()
