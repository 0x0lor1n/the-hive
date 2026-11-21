#!/usr/bin/env python3
"""The second-level dispatch of the EC's host commands: which command a shared handler sends where.

    ec-mailbox-map.py <image>          every dispatcher, its commands and branch targets
    ec-mailbox-map.py <image> <cmd>    only the dispatchers that compare against <cmd>

A dispatcher loads the address of the command byte and compares the byte
against a chain of immediates. Per load of that address, this prints the
`cmp #imm` / `beq` pairs of the 0x200 bytes that follow, as command->target.
The compare trees do not end at the first return, so the walk takes the whole
span: a pair that belongs to the next function is printed with the rest.

Reads the image and the board file. Writes nothing.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecimage  # noqa: E402
from ecimage import board  # noqa: E402

TOOL = "ec-mailbox-map"
SPAN = 0x200


def literal_sites(img, b):
    """VAs of the `ldr rX, [pc, #imm]` that load the address of the command byte."""
    reg = img.re["cmd_reg"]
    return [i.address for i in img.md().disasm(b, img.base)
            if i.mnemonic.startswith("ldr") and "#" in i.op_str and img.literal(i) == reg]


def chain(img, b, va):
    hits, pend = [], None
    off = va - img.base
    for i in img.md().disasm(b[off:off + SPAN], va):
        if i.mnemonic == "cmp" and "#" in i.op_str:
            try:
                pend = int(i.op_str.split("#")[1], 16)
            except ValueError:
                pend = None
        elif i.mnemonic.startswith("beq") and pend is not None:
            hits.append((pend, i.op_str.lstrip("#")))
            pend = None
    return hits


def main():
    a = sys.argv[1:]
    if not 1 <= len(a) <= 2:
        board.usage(__doc__)
    want = None
    try:
        if len(a) > 1:
            want = int(a[1], 0)
    except ValueError:
        board.usage(__doc__)
    img = ecimage.Image(TOOL, a[0])
    b = img.b[:img.body_end - img.base]
    for va in literal_sites(img, b):
        hits = chain(img, b, va)
        if not hits or (want is not None and want not in [c for c, _ in hits]):
            continue
        print(f"{va:#08x}: " + " ".join(f"{c:#04x}->{t}" for c, t in hits))


if __name__ == "__main__":
    main()
