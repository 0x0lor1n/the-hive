#!/usr/bin/env python3
"""Print the records of the EC's own key-value log, one line each, per bank.

Record layout as read off the dumps: <len> <payload ...> <aa>, len counts the
whole record up to and including 0xaa, padded to 4 bytes. Pad byte 00 vs ff
and 4-byte records without pad are printed as they are; what they mean is not
known. A record that does not parse ends its bank with one BAD line.

    ec-kvlog <image> [image..]    a full 16 MiB dump or an EC region slice

Reads the images and the board file. Writes nothing.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "ec-kvlog"
FULL = 16 << 20


def region(b, path):
    """The image's EC region, after the header gate."""
    ec = b["ec"]
    try:
        with open(path, "rb") as f:
            d = f.read()
    except OSError as e:
        sys.exit(f"{TOOL}: not started, {path}: {e.strerror}")
    if len(d) not in (FULL, ec["size"]):
        sys.exit(f"{TOOL}: not started, {path} is {len(d):#x} bytes, "
                 f"neither a full dump nor an EC region slice ({ec['size']:#x})")
    o = ec["region"] if len(d) == FULL else 0
    board.header_ok(TOOL, b, d, o, path)
    return d[o:o + ec["size"]]


def records(e, start, size):
    o, end = start, start + size
    while o < end:
        n = e[o]
        if n == 0xFF:
            return
        if n < 3 or o + n > end or e[o + n - 1] != 0xAA:
            yield o, None, e[o:min(o + 16, end)]
            return
        pad = (-n) % 4
        yield o, e[o + n:o + n + pad], e[o:o + n]
        o += n + pad


def main():
    if len(sys.argv) < 2:
        board.usage(__doc__)
    b = board.load(TOOL)
    ec = b["ec"]
    images = [(path, region(b, path)) for path in sys.argv[1:]]
    for path, e in images:
        print(f"== {path}")
        for bank in ec["kvlog"]:
            for o, pad, rec in records(e, bank, ec["kvlog_size"]):
                va = ec["region"] + o
                if pad is None:
                    print(f"  {va:#x} BAD {rec.hex(' ')}")
                    continue
                print(f"  {va:#x} pad={pad.hex() or '-':<6} {rec.hex(' ')}")


if __name__ == "__main__":
    main()
