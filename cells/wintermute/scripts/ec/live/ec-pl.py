#!/usr/bin/env python3
"""The power-limit row the EC has loaded and what selected it, through the EC's memory peek. Root.

    ec-pl [--lock <file>] [--timer <unit>] show

Prints the selector's inputs, the cached row and the same row of its table.
Only the addresses under [ec.pl] in the board file are peeked.

Reads the board file and, through the mailbox, EC memory. Writes the mailbox only.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402

TOOL = "ec-pl"


def words(pl):
    """{va: label} in the order they are read."""
    def three(key, name):
        return {pl[key] + 4 * n: f"{name} +{4 * n}" for n in range(3)}

    return {
        pl["power_state"]: "power state, byte 0 (3 = S0)",
        pl["adapter"]: f"adapter W = bytes 2..3 (u16 0x{pl['adapter'] + 2:X})",
        pl["reasons"]: "byte 0 decay floor, byte 1 state machine, bytes 2..3 reason mask",
        **three("cached_row", "cached row"),
        pl["ramp"]: f"battery ramp pair (u16 0x{pl['ramp']:X}, u16 0x{pl['ramp'] + 2:X})",
        **three("table_row", pl["table_row_name"]),
    }


def row(v, base):
    r = b"".join(v[base + 4 * n].to_bytes(4, "little") for n in range(3))
    return (f"k1 {r[0]} k2 {r[1]} PL1 {r[2]} W PL2 {r[3]} W +4 {r[4] | r[5] << 8} +6 {r[6] | r[7] << 8} "
            f"+8 {r[8]} +9 {r[9]}  raw {r.hex()}")


def main():
    lock, timer, a = ecmailbox.options(__doc__, sys.argv[1:])
    if a != ["show"]:
        board.usage(__doc__)
    b = board.load(TOOL)
    pl = b["ec"]["pl"]
    names = words(pl)
    with ecmailbox.session(TOOL, b, lock, timer, tuple(names)) as mb:
        v = {va: mb.peek(va) for va in names}
        for va, name in names.items():
            print(f"{va:#08x} {v[va]:#010x}  {name}")
        print("cached row:      " + row(v, pl["cached_row"]))
        print(f"{pl['table_row_name'] + ':':<17}" + row(v, pl["table_row"]))
        print(f"adapter {v[pl['adapter']] >> 16} W, reason mask {v[pl['reasons']] >> 16:#06x}, "
              f"power state {v[pl['power_state']] & 0xFF}")


if __name__ == "__main__":
    main()
