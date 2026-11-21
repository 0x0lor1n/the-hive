#!/usr/bin/env python3
"""The EC's host-command table: every command with its handler.

    ec-cmd-table.py <image>              every entry, sorted by command
    ec-cmd-table.py <image> <handler>    only the commands routed to that VA

The table holds 8-byte entries {u32 thumb handler, u16 flags, u16 command} up
to a null handler. One walker runs every entry of the command the host sent,
in table order: flags 2 ends the search, 1 goes on to the next entry of the
same command (`+next`), 3 is the entry run when nothing matched (`default`).
Several commands share a handler, which reads the command byte again and
branches: `ec-mailbox-map.py` prints those second-level trees. The text after
a handler is `[ec.re.names]` of the board file, for the commands whose handler
was read.

Reads the image and the board file. Writes nothing.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecimage  # noqa: E402
from ecimage import board  # noqa: E402

TOOL = "ec-cmd-table"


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
    names = {int(k, 16): v for k, v in img.re["names"].items()}
    rows = img.commands()
    for cmd, h, flags in sorted(rows):
        if want is not None and h != want:
            continue
        note = {1: "+next  ", 3: "default  "}.get(flags, "")
        print(f"{cmd:#04x}  {h:#08x}  {note}{names.get(cmd, '')}".rstrip())
    if want is None:
        print(f"\n{len(rows)} entries, {len(set(c for c, _, f in rows if f != 3))} commands, "
              f"{len(set(h for _, h, _ in rows))} handlers")


if __name__ == "__main__":
    main()
