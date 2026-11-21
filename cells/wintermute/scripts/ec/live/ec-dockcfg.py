#!/usr/bin/env python3
"""The EC's dock-config properties, which the vendor BIOS sets from its setup tokens. Root.

    ec-dockcfg [--lock <file>] [--timer <unit>] get              every PID of the board file
    ec-dockcfg [--lock <file>] [--timer <unit>] set <pid> <val>  set one, then get them all

The EC pushes the config to the PD controller when a dock attaches and on a
full reset. The fields sit in VBAT RAM: they survive a reboot and read 0
after the coin cell was out.

Reads the board file and the mailbox. Writes the mailbox; `set` writes one
field of the EC's VBAT RAM.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402

TOOL = "ec-dockcfg"


def prop(mb, cmd, op, pid, val):
    """One property command with length 1; returns (status, data byte)."""
    return mb.command(cmd, [op, pid & 0xFF, pid >> 8, 0, 0, 1, val], [ecmailbox.STATUS, ecmailbox.ARGS + 6])


def number(s, base):
    try:
        return int(s, base)
    except ValueError:
        board.usage(__doc__)


def main():
    lock, timer, a = ecmailbox.options(__doc__, sys.argv[1:])
    if a != ["get"] and not (len(a) == 3 and a[0] == "set"):
        board.usage(__doc__)
    b = board.load(TOOL)
    dock = b["ec"]["dock"]
    pids = {int(k, 16): v for k, v in dock["pids"].items()}
    pid = val = st = None
    if a[0] == "set":
        pid, val = number(a[1], 16), number(a[2], 0)
        if pid not in pids:
            sys.exit(f"{TOOL}: not started, pid {pid:#x} is not one of {', '.join(f'{p:#x}' for p in pids)}")
        mask = pids[pid][1]
        top = mask // (mask & -mask)
        if not 0 <= val <= top:
            sys.exit(f"{TOOL}: not started, pid {pid:#x} is a field of mask {mask:#04x}: 0..{top}")

    with ecmailbox.session(TOOL, b, lock, timer) as mb:
        if pid is not None:
            st, _ = prop(mb, dock["cmd"], 1, pid, val)
            print(f"set pid {pid:#06x} = {val:#04x}: status {st:#04x}")
        got = {}
        for p, (i, mask, bit) in pids.items():
            status, got[p] = prop(mb, dock["cmd"], 0, p, 0)
            print(f"pid {p:#06x} (vbat {i:#04x} mask {mask:#04x}, pd bit {bit if bit >= 0 else '-'}): "
                  f"status {status:#04x} value {got[p]:#04x}")
        if pid is not None:
            if st or got[pid] != val:
                raise ecmailbox.Stopped(f"pid {pid:#x}: the set of {val:#04x} got status {st:#04x} "
                                        f"and the field reads {got[pid]:#04x}")
            print(f"{TOOL}: OK pid {pid:#06x} reads {val:#04x}")


if __name__ == "__main__":
    main()
