#!/usr/bin/env python3
"""The token table of a Dell BIOS module: which tokens it knows, and each one's row. Writes nothing.

    dell-tokens.py <pe32-body> [<token> ..]

    <pe32-body>   the PE32 section body of a module, as uefiextract writes
                  it (`uefiextract <bios region> all`, then `body.bin`
                  under the module's `PE32 image section`)
    <token>       hex; without any, every row

A token is the id of one BIOS setting. The EC's property ids are the same
numbers: the ids of `[ec.dock.pids]` and `[ec.kbd]` in the board file are
rows of this table.

The table is found by its shape: rows of six little-endian quadwords, the
token first, then an offset that is the same in every row and points at 16
bytes that read as a GUID, two small words, two offsets into the code. What
the two words and the two functions are was not read. In BIOS 1.16.0 of the
LA-E152P the table has 101 rows and sits in two modules, the same rows in
both. Their file GUIDs:

    B43B03C4-FEB0-410B-A0A0-C25B1C8F8DD8
    E0F2E558-993B-43A9-88C8-D5308BCEBBBE

The BIOS region itself holds them compressed.

Reads <pe32-body>.
"""
import os
import struct
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "dell-tokens"
ROW = 48
MIN_ROWS = 16


def row(d, o):
    """The six quadwords at o when they have a row's shape, else None."""
    if o < 0 or o + ROW > len(d):
        return None
    q = struct.unpack_from("<6Q", d, o)
    ok = 0 < q[0] < 0x10000 and 0 < q[1] < len(d) and q[2] < 0x100 and q[3] < 0x100 and all(0 < x < len(d) for x in q[4:])
    return q if ok else None


def find(d):
    """(offset, rows) of the longest run of rows that share their second quadword."""
    best = (0, [])
    for phase in range(0, ROW, 8):
        o = phase
        while o + ROW <= len(d):
            first = row(d, o)
            if not first:
                o += ROW
                continue
            rows = [first]
            while (nxt := row(d, o + len(rows) * ROW)) and nxt[1] == first[1]:
                rows.append(nxt)
            if len(rows) > len(best[1]):
                best = (o, rows)
            o += len(rows) * ROW
    return best


def main():
    a = sys.argv[1:]
    if not a:
        board.usage(__doc__)
    want = []
    try:
        want = [int(x, 16) for x in a[1:]]
    except ValueError:
        board.usage(__doc__)
    try:
        with open(a[0], "rb") as f:
            d = f.read()
    except OSError as e:
        sys.exit(f"{TOOL}: not started, {a[0]}: {e.strerror}")
    at, rows = find(d)
    if len(rows) < MIN_ROWS:
        sys.exit(f"{TOOL}: not started, no token table of {MIN_ROWS} rows or more in {a[0]}; "
                 "a module inside the BIOS region is compressed")

    guid = rows[0][1]
    print(f"table {at:#x}..{at + len(rows) * ROW:#x}, {len(rows)} rows; every row points at {guid:#x}: "
          f"{d[guid:guid + 16].hex(' ')}")
    by_token = {q[0]: (n, q) for n, q in enumerate(rows)}
    for t in want or by_token:
        if t not in by_token:
            print(f"{t:#06x} not in the table")
            continue
        n, q = by_token[t]
        print(f"{t:#06x} row {n:3d} at {at + n * ROW:#06x}: words {q[2]} {q[3]}, code {q[4]:#x} {q[5]:#x}")


if __name__ == "__main__":
    main()
