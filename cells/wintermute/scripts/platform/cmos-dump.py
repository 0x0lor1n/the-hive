#!/usr/bin/env python3
"""Both banks of the RTC's CMOS RAM as hex. Writes the two CMOS index ports. Root.

    cmos-dump.py dump

A line is `<bank>:<offset>` and 16 bytes. Bank 0 is index 0x00..0x7f through
ports 0x70 / 0x71, without the clock and status bytes 0x00..0x0d (printed as
`--`); bank 1 is the upper 128 bytes through 0x72 / 0x73.

Two dumps show what a firmware build, or a board left without its coin cell,
changed in CMOS.

The kernel's RTC driver uses index port 0x70 under its own lock, which this
probe cannot take: a clock read that falls between an index write here and
its data read gets the wrong byte.

Reads the board file and /dev/port. Writes the index ports 0x70 and 0x72;
0x70 is left at 0x0d, a status register, with the NMI mask bit clear.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402
import pcibus  # noqa: E402

TOOL = "cmos-dump"
BANKS = ((0x70, 0x71), (0x72, 0x73))
CLOCK = range(0x0E)
IDLE = 0x0D


def bank(port, n):
    idx, data = BANKS[n]
    out = []
    for i in range(128):
        if n == 0 and i in CLOCK:
            out.append(None)
            continue
        port.wr(idx, i)
        out.append(port.rd(data))
    return out


def main():
    if sys.argv[1:] != ["dump"]:
        board.usage(__doc__)
    b = board.load(TOOL)

    with pcibus.session(TOOL, b, "/dev/port"):
        try:
            port = ecmailbox.Port()
        except OSError as e:
            sys.exit(f"{TOOL}: not started, /dev/port: {e.strerror}")
        try:
            banks = [bank(port, n) for n in range(len(BANKS))]
        finally:
            port.wr(BANKS[0][0], IDLE)
        for n, vals in enumerate(banks):
            for r in range(0, 128, 16):
                print(f"{n}:{r:02x}  " + " ".join("--" if v is None else f"{v:02x}" for v in vals[r:r + 16]))
    print(f"{TOOL}: done, {sum(v is not None for vals in banks for v in vals)} bytes")


if __name__ == "__main__":
    main()
